#!/usr/bin/env python3
"""Generate image-only RSS entries. All public files are static."""
import argparse
import contextlib
import datetime as dt
import email.utils
import fcntl
import hashlib
import html
import io
import json
import logging
import os
from pathlib import Path
import random
import re
import sqlite3
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
WEB = Path(os.getenv('WEB_ROOT', '/var/www/autopost'))
BASE = os.getenv('BASE_URL', '').rstrip('/')
KEY = os.getenv('GPTUNNEL_API_KEY', '')
MODEL = os.getenv('IMAGE_MODEL', 'seedream-4')
AR = os.getenv('IMAGE_AR', '1:1')
MODE = os.getenv('TITLE_MODE', 'empty')
MAX = int(os.getenv('FEED_MAX_ITEMS', '10'))
KEEP = int(os.getenv('MAX_KEEP_IMAGES', '300'))
RENDER = os.getenv('RENDER_MODE', 'image').lower()
NS = {'media':'http://search.yahoo.com/mrss/', 'content':'http://purl.org/rss/1.0/modules/content/', 'atom':'http://www.w3.org/2005/Atom'}
for k, v in NS.items(): ET.register_namespace(k, v)


def setup():
    u = urlparse(BASE)
    if u.scheme not in ('http', 'https') or not u.netloc or u.path or u.query or u.fragment or u.username: raise ValueError('BASE_URL должен быть вида http://IP или https://домен без пути')
    if MODE not in ('empty','space','zwsp','dot','custom') or RENDER not in ('image','html'): raise ValueError('Неверный TITLE_MODE или RENDER_MODE')
    if AR not in ('1:1','16:9','9:16','4:3','3:4','21:9','9:21'): raise ValueError('Неверный IMAGE_AR')
    if MAX < 1 or KEEP < MAX: raise ValueError('MAX_KEEP_IMAGES должен быть не меньше FEED_MAX_ITEMS >= 1')
    for p in (WEB, WEB/'img', WEB/'p'): p.mkdir(parents=True, exist_ok=True)


def atomic(path, data):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.autopost-')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def db():
    conn = sqlite3.connect(ROOT/'state.db')
    conn.execute('CREATE TABLE IF NOT EXISTS posts (id TEXT PRIMARY KEY, created TEXT NOT NULL, image TEXT NOT NULL, size INTEGER NOT NULL, theme TEXT NOT NULL, dialogue TEXT NOT NULL)')
    return conn


def safe(text):
    if re.search(r'насили|убий|ненавист|порн|эротик|экстремизм|терроризм|наркотик|\+?\d[\d ()-]{8,}\d|https?://|@[\w]+', text, re.I):
        raise ValueError('Текст отклонён фильтром безопасности')


def api(method, path, body=None, retries=3):
    if not KEY: raise ValueError('Не задан GPTUNNEL_API_KEY')
    for attempt in range(retries):
        try:
            r = requests.request(method, 'https://gptunnel.ru'+path, headers={'Authorization': KEY, 'Content-Type':'application/json'}, json=body, timeout=35, allow_redirects=False)
            if r.status_code in (429,500,502,503,504): r.raise_for_status()
            if not r.ok:
                # Never log response bodies: upstream could echo the key or private data.
                raise ValueError(f'GPTunnel HTTP {r.status_code}; проверьте модель и настройки')
            data = r.json()
            if not isinstance(data, dict): raise ValueError('Неожиданный формат ответа GPTunnel')
            if data.get('code', 0) != 0: raise ValueError(f"GPTunnel code={data.get('code')}; проверьте настройки")
            return data
        except (requests.RequestException, requests.exceptions.JSONDecodeError) as e:
            if attempt == retries-1: raise RuntimeError('GPTunnel: ошибка сети или некорректный ответ') from e
            time.sleep(2**attempt)


def prompt_for(conn):
    data = json.loads((ROOT/'themes.json').read_text(encoding='utf-8'))
    recent = conn.execute('SELECT theme, dialogue FROM posts ORDER BY rowid DESC LIMIT 12').fetchall()
    unused = [t for t in data['themes'] if t not in [r[0] for r in recent]] or data['themes']
    theme, style = random.choice(unused), random.choice(data['styles'])
    safe(theme); safe(style)
    history = '; '.join(f'{t}: {d[:250]}' for t,d in recent)
    prompt = (f'Вымышленная короткая переписка на русском языке: {theme}. {style}. '
              'Только вымышленные имена и абстрактные аватары. Без настоящих людей, знаменитостей, телефонов, адресов, ников, ссылок, логотипов брендов, 18+, насилия и ненависти. '
              'Дружелюбный юмор без оскорблений. Не повторяй темы и диалоги: '+history)
    if history: safe(history)
    return theme, prompt


def generate_image(prompt):
    # Creative Lab v2 exposes each model's real parameter schema.
    catalog = api('GET', '/api/v2/media/models?type=IMAGE')
    model = next((m for m in catalog.get('models', []) if m.get('id') == MODEL), None)
    if not model: raise ValueError('IMAGE_MODEL отсутствует в доступном каталоге изображений GPTunnel')
    params = {}
    ar_param = next((p for p in model.get('params', []) if p.get('key') in ('aspect_ratio','ar')), None)
    if ar_param:
        options = [o.get('value') for o in ar_param.get('options', [])]
        if options and AR not in options: raise ValueError('IMAGE_AR не поддерживается выбранной моделью')
        params[ar_param['key']] = AR
    elif AR != '1:1': raise ValueError('У модели нет параметра соотношения сторон; IMAGE_AR не применим')
    body = {'model': MODEL, 'prompt':prompt+' Создай реалистичный скриншот мессенджера с хорошо читаемым русским текстом, временем сообщений и статусом прочитано.', 'params':params, 'idempotency_key':str(uuid.uuid4())}
    task = api('POST', '/api/v2/media/tasks', body)
    task_id = task.get('id', '')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', str(task_id)): raise ValueError('GPTunnel не вернул корректный id задачи')
    deadline = time.monotonic()+300
    while task.get('status') in ('queued','running') and time.monotonic()<deadline:
        time.sleep(5); task = api('GET', '/api/v2/media/tasks/'+task_id)
    if task.get('status') != 'done': raise RuntimeError(f"Генерация не завершилась успешно: status={task.get('status')}; task_id={task_id}")
    result = task.get('result') or []
    url = result[0].get('url', '') if result and isinstance(result[0], dict) else ''
    if urlparse(url).scheme != 'https': raise ValueError('GPTunnel не вернул HTTPS-ссылку на изображение')
    with requests.get(url, timeout=60, stream=True) as r:
        r.raise_for_status(); out = bytearray()
        for chunk in r.iter_content(65536):
            out.extend(chunk)
            if len(out)>30_000_000: raise ValueError('Изображение слишком большое')
    return bytes(out), ''


def generate_html(prompt):
    body={'model':os.getenv('CHAT_MODEL','deepseek-v4-flash'),'messages':[{'role':'system','content':'Ты пишешь безопасные короткие вымышленные диалоги на русском.'},{'role':'user','content':prompt+' Верни только JSON: {"name":"имя", "messages":[{"side":"left или right", "text":"текст"}]}. 4-7 коротких сообщений.'}],'useWalletBalance':True}
    response=api('POST','/v1/chat/completions',body)
    text=response['choices'][0]['message']['content'].strip()
    text=re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    obj=json.loads(text); safe(json.dumps(obj, ensure_ascii=False))
    messages=obj['messages']; name=str(obj['name'])
    if not 2<=len(messages)<=7 or len(name)>40: raise ValueError('Некорректный диалог')
    bubbles=[]
    for m in messages:
        s=m.get('side'); t=m.get('text')
        if s not in ('left','right') or not isinstance(t,str) or not 0<len(t)<=180: raise ValueError('Некорректное сообщение')
        bubbles.append(f'<div class="{s}">{html.escape(t)}<small>12:34 {"✓✓" if s=="right" else ""}</small></div>')
    page='''<meta charset="utf-8"><style>*{box-sizing:border-box}body{margin:0;background:#e3edf2;font:32px sans-serif}.bar{background:#fff;padding:40px;color:#24313c}.chat{padding:40px;display:flex;flex-direction:column;gap:24px}.left,.right{max-width:80%;padding:24px;border-radius:24px;background:white}.right{align-self:flex-end;background:#cdecc5}small{display:block;text-align:right;font-size:18px;color:#788d92}</style><div class="bar">● &nbsp;'''+html.escape(name)+'</div><div class="chat">'+''.join(bubbles)+'</div>'
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True, args=['--no-sandbox'])
        pg=browser.new_page(viewport={'width':1080,'height':1080},device_scale_factor=1)
        pg.set_content(page); img=pg.screenshot(type='png'); browser.close()
    return img, text


def jpeg(raw):
    with Image.open(io.BytesIO(raw)) as im:
        im=ImageOps.exif_transpose(im).convert('RGB')
        width=max(1080,min(1600,im.width)); height=round(im.height*width/im.width)
        if height>5000: raise ValueError('Недопустимый размер изображения')
        im=im.resize((width,height), Image.Resampling.LANCZOS)
        out=io.BytesIO(); im.save(out,'JPEG',quality=90,optimize=True); return out.getvalue()


def title(mode): return {'empty':'','space':' ','zwsp':'\u200b','dot':'.','custom':os.getenv('CUSTOM_TITLE','')}[mode]


def make_feed(rows, mode, filename='feed.xml'):
    rss=ET.Element('rss',{'version':'2.0'}); ch=ET.SubElement(rss,'channel')
    for tag,val in [('title','Лента'),('link',BASE+'/'),('description','Новые изображения')]: ET.SubElement(ch,tag).text=val
    ET.SubElement(ch,'{'+NS['atom']+'}link',{'href':BASE+'/'+filename,'rel':'self','type':'application/rss+xml'})
    for id,created,image,size,theme,dialogue in rows:
        item=ET.SubElement(ch,'item'); url=BASE+'/img/'+image
        for tag,val in [('title',title(mode)),('link',BASE+'/p/'+id+'.html'),('guid',id),('pubDate',created)]:
            node=ET.SubElement(item,tag, {'isPermaLink':'false'} if tag=='guid' else {}); node.text=val
        ET.SubElement(item,'enclosure',{'url':url,'type':'image/jpeg','length':str(size)})
        ET.SubElement(item,'{'+NS['media']+'}content',{'url':url,'type':'image/jpeg','medium':'image','fileSize':str(size)})
        ET.SubElement(item,'{'+NS['content']+'}encoded').text='<img src="'+html.escape(url,quote=True)+'" />'
    atomic(WEB/filename, ET.tostring(rss,encoding='utf-8',xml_declaration=True))


def latest(conn): return conn.execute('SELECT * FROM posts ORDER BY rowid DESC LIMIT ?', (MAX,)).fetchall()

def create(conn, dry=False):
    theme,prompt=prompt_for(conn)
    raw,dialogue = generate_html(prompt) if RENDER=='html' else generate_image(prompt)
    data=jpeg(raw); now=dt.datetime.now(dt.timezone.utc)
    id=now.strftime('%Y%m%d%H%M%S')+'-'+hashlib.sha256(data+os.urandom(16)).hexdigest()[:10]; filename=id+'.jpg'
    atomic(WEB/'img'/filename,data)
    if dry:
        print('Изображение (не опубликовано): '+BASE+'/img/'+filename); return
    url=BASE+'/img/'+filename
    doc='<!doctype html><html><head><meta charset="utf-8"><meta property="og:title" content=""><meta property="og:image" content="'+html.escape(url,quote=True)+'"></head><body style="margin:0"><img src="'+html.escape(url,quote=True)+'" alt="" style="max-width:100%;height:auto"></body></html>'
    atomic(WEB/'p'/(id+'.html'),doc.encode())
    conn.execute('INSERT INTO posts VALUES (?,?,?,?,?,?)',(id,email.utils.format_datetime(now,usegmt=True),filename,len(data),theme,dialogue)); conn.commit()
    make_feed(latest(conn),MODE)
    print('Опубликовано: '+url)


def cleanup(conn):
    # Protect all rows currently referenced by production and experimental feeds.
    protected=set()
    for feed in WEB.glob('feed*.xml'):
        try: protected.update(n.text for n in ET.parse(feed).findall('./channel/item/guid') if n.text)
        except ET.ParseError: raise ValueError(f'Повреждён {feed}; очистка отменена')
    images=sorted((WEB/'img').glob('*.jpg'), key=lambda p:p.stat().st_mtime, reverse=True)
    remaining=len(images)
    for p in reversed(images):
        if remaining<=KEEP: break
        if p.stem in protected: continue
        p.unlink(); (WEB/'p'/(p.stem+'.html')).unlink(missing_ok=True); remaining-=1
    if remaining>KEEP: print('Часть изображений сохранена: на них ссылаются ленты')


def validate():
    tree=ET.parse(WEB/'feed.xml'); ch=tree.find('channel')
    if tree.getroot().get('version')!='2.0' or ch is None: raise ValueError('Не RSS 2.0')
    for name in ('title','link','description'):
        if not ch.findtext(name): raise ValueError('Отсутствует channel/'+name)
    if ch.find('{'+NS['atom']+'}link') is None: raise ValueError('Нет atom:link')
    seen=set()
    for item in ch.findall('item'):
        for name in ('title','link','guid','pubDate','enclosure','{'+NS['media']+'}content'):
            if item.find(name) is None: raise ValueError('Нет поля '+name)
        guid=item.findtext('guid'); enc=item.find('enclosure'); date=email.utils.parsedate_to_datetime(item.findtext('pubDate'))
        if not guid or guid in seen or item.find('guid').get('isPermaLink')!='false' or not date or date.utcoffset()!=dt.timedelta(0): raise ValueError('Некорректные guid/pubDate')
        seen.add(guid)
        if enc.get('type')!='image/jpeg' or int(enc.get('length','0'))<1: raise ValueError('Некорректное enclosure')
        with requests.get(enc.get('url'),timeout=20,stream=True) as r:
            r.raise_for_status()
            if not r.headers.get('Content-Type','').lower().startswith('image/jpeg'): raise ValueError('Картинка отдаётся не как JPEG')
    print('Лента валидна; записей:',len(seen))


def main():
    ap=argparse.ArgumentParser(); sub=ap.add_subparsers(dest='command',required=True)
    sub.add_parser('once').add_argument('--dry-run',action='store_true')
    for x in ('experiment','validate-feed','cleanup'): sub.add_parser(x)
    args=ap.parse_args(); setup()
    with open(ROOT/'autopost.lock','a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError('Другой запуск уже выполняется')
        with contextlib.closing(db()) as conn:
            if args.command=='once': create(conn,args.dry_run)
            elif args.command=='experiment':
                rows=latest(conn)
                if not rows: create(conn); rows=latest(conn)
                for mode in ('empty','space','zwsp','dot'):
                    filename='feed_'+mode+'.xml'; make_feed(rows[:1],mode,filename); print(BASE+'/'+filename)
            elif args.command=='validate-feed': validate()
            else: cleanup(conn)
if __name__=='__main__':
    try: main()
    except Exception as e:
        print(f'Ошибка: {e}',file=sys.stderr); sys.exit(1)
