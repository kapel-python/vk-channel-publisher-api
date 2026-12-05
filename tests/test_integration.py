"""Offline end-to-end exercise with a simulated provider and an actual HTTP server."""
import contextlib
import io
import json
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from PIL import Image
import requests
import autopost as a


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.xml': 'application/rss+xml; charset=utf-8'}
    def log_message(self, *_): pass


class Response:
    def __init__(self, payload=None, content=b''):
        self.payload = payload
        self.content = content
        self.status_code = 200
        self.ok = True
    def json(self): return self.payload
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def raise_for_status(self): pass
    def iter_content(self, _): yield self.content


class IntegrationTests(unittest.TestCase):
    def test_published_feed_is_served_over_http(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'themes.json').write_text(json.dumps({'themes':['друзья обсуждают погоду'], 'styles':['светлая тема']}, ensure_ascii=False))
            server = ThreadingHTTPServer(('127.0.0.1', 0), lambda *args, **kw: Handler(*args, directory=directory, **kw))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            address = f'http://127.0.0.1:{server.server_port}'
            img = io.BytesIO()
            Image.new('RGB', (1080,1080), '#dce9ed').save(img, format='PNG')
            original_get = requests.get
            seen = []
            def api_request(method, url, **kwargs):
                seen.append((method, urlparse(url).path, kwargs.get('json')))
                if url.endswith('/api/v2/media/models?type=IMAGE'):
                    return Response({'models':[{'id':'seedream-4','params':[{'key':'aspect_ratio','options':[{'value':'1:1'}]}]}]})
                if method == 'POST' and url.endswith('/api/v2/media/tasks'):
                    return Response({'id':'mock-task', 'status':'running', 'code':0})
                if url.endswith('/api/v2/media/tasks/mock-task'):
                    return Response({'id':'mock-task','status':'done','code':0,'result':[{'url':'https://mock.example/image.png'}]})
                raise AssertionError('Unexpected simulated API request')
            def get(url, **kwargs):
                if url == 'https://mock.example/image.png': return Response(content=img.getvalue())
                return original_get(url, **kwargs)
            patches = [mock.patch.object(a, 'ROOT', root),mock.patch.object(a, 'WEB',root),mock.patch.object(a,'BASE',address),mock.patch.object(a,'KEY','test-key'),mock.patch.object(a,'MODEL','seedream-4'),mock.patch.object(a,'AR','1:1'),mock.patch.object(a,'MODE','empty'),mock.patch.object(a,'RENDER','image'),mock.patch.object(a,'MAX',10),mock.patch.object(a,'KEEP',10),mock.patch.object(a.requests,'request',side_effect=api_request),mock.patch.object(a.requests,'get',side_effect=get),mock.patch.object(a.time,'sleep')]
            with contextlib.nullcontext():
                for p in patches: p.start()
                try:
                    a.setup()
                    with a.db() as conn:
                        a.create(conn)
                        rows = a.latest(conn)
                        for mode in ('empty','space','zwsp','dot'):
                            a.make_feed(rows[:1],mode,'feed_'+mode+'.xml')
                    a.validate()
                    # Use a Session for HTTP checks to avoid the mocked top-level request function.
                    session = requests.Session()
                    feed = session.get(address+'/feed.xml',timeout=5)
                    self.assertEqual(feed.status_code, 200)
                    self.assertEqual(feed.headers['Content-Type'], 'application/rss+xml; charset=utf-8')
                    item = ET.fromstring(feed.content).find('./channel/item')
                    enclosure = item.find('enclosure')
                    image = session.get(enclosure.get('url'),timeout=5)
                    self.assertEqual(image.status_code,200)
                    self.assertEqual(image.headers['Content-Type'],'image/jpeg')
                    self.assertEqual(len(image.content),int(enclosure.get('length')))
                    with Image.open(io.BytesIO(image.content)) as picture:
                        self.assertEqual((picture.format,picture.width),('JPEG',1080))
                    page = session.get(item.findtext('link'),timeout=5)
                    self.assertIn('property="og:image"',page.text)
                    for mode in ('empty','space','zwsp','dot'):
                        response = session.get(address+'/feed_'+mode+'.xml',timeout=5)
                        self.assertEqual(ET.fromstring(response.content).findtext('./channel/item/guid'), item.findtext('guid'))
                    self.assertEqual([x[1] for x in seen],['/api/v2/media/models','/api/v2/media/tasks','/api/v2/media/tasks/mock-task'])
                finally:
                    for p in reversed(patches): p.stop()


if __name__ == '__main__': unittest.main()
