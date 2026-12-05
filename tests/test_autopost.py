import datetime
import email.utils
import io
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

from PIL import Image
import autopost as a


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.patches=[mock.patch.object(a,'WEB',Path(self.tmp.name)),mock.patch.object(a,'BASE','http://example.test'), mock.patch.object(a,'ROOT',Path(self.tmp.name)),mock.patch.object(a,'MAX',10),mock.patch.object(a,'KEEP',10)]
        for p in self.patches: p.start()
        (a.WEB/'img').mkdir(); (a.WEB/'p').mkdir()
        (a.ROOT/'themes.json').write_text('{"themes":["друзья"],"styles":["светлая"]}')
        self.conn=a.db()
    def tearDown(self):
        self.conn.close()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()
    def sample(self):
        b=io.BytesIO(); Image.new('RGB',(50,50),'white').save(b,format='PNG'); return b.getvalue()
    def test_once_and_experiment_feeds(self):
        with mock.patch.object(a,'generate_image',return_value=(self.sample(),'')):
            a.create(self.conn)
        rows=a.latest(self.conn); self.assertEqual(len(rows),1)
        image=a.WEB/'img'/rows[0][2]
        with Image.open(image) as img:
            self.assertEqual(img.format,'JPEG'); self.assertEqual(img.width,1080); self.assertFalse(img.getexif())
        for mode, expected in [('empty',''),('space',' '),('zwsp','\u200b'),('dot','.')]:
            a.make_feed(rows,mode,'feed_'+mode+'.xml')
            tree=ET.parse(a.WEB/('feed_'+mode+'.xml')); item=tree.find('./channel/item')
            self.assertEqual(item.findtext('title'),expected)
            self.assertEqual(item.findtext('guid'),rows[0][0])
            self.assertEqual(item.find('enclosure').get('length'),str(image.stat().st_size))
            self.assertTrue(item.findtext('{'+a.NS['content']+'}encoded').startswith('<img'))
            self.assertIsNone(item.find('description'))
            self.assertEqual(email.utils.parsedate_to_datetime(item.findtext('pubDate')).utcoffset(),datetime.timedelta(0))
    def test_dry_run_does_not_publish(self):
        with mock.patch.object(a,'generate_image',return_value=(self.sample(),'')):
            a.create(self.conn,True)
        self.assertFalse(a.latest(self.conn)); self.assertFalse((a.WEB/'feed.xml').exists())
    def test_failure_does_not_publish(self):
        with mock.patch.object(a,'generate_image',side_effect=RuntimeError('failed')):
            with self.assertRaises(RuntimeError): a.create(self.conn)
        self.assertFalse(a.latest(self.conn)); self.assertFalse((a.WEB/'feed.xml').exists())
    def test_cleanup_protects_feed_items(self):
        with mock.patch.object(a,'generate_image',return_value=(self.sample(),'')):
            a.create(self.conn)
        row=a.latest(self.conn)[0]
        with mock.patch.object(a,'KEEP',0): a.cleanup(self.conn)
        self.assertTrue((a.WEB/'img'/row[2]).exists())
    def test_api_creates_idempotent_task_and_polls(self):
        replies=[{'models':[{'id':'seedream-4','params':[{'key':'aspect_ratio','options':[{'value':'1:1'}]}]}]}, {'id':'abc','status':'running'}, {'id':'abc','status':'done','result':[{'url':'https://cdn.example/test.jpg'}]}]
        class Resp:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def raise_for_status(self): pass
            def iter_content(self,*args): return iter([b'picture'])
        with mock.patch.object(a,'api',side_effect=replies) as api, mock.patch.object(a.requests,'get',return_value=Resp()), mock.patch.object(a.time,'sleep'):
            result,_=a.generate_image('test')
        self.assertEqual(result,b'picture'); self.assertTrue(api.call_args_list[1].args[2]['idempotency_key'])
        self.assertEqual(api.call_args_list[1].args[2]['params'],{'aspect_ratio':'1:1'})

if __name__=='__main__': unittest.main()
