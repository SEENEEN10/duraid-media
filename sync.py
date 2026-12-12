# ينقل ملفات قناة kotobduraid (PDF وصوت وفيديو) من تليجرام إلى archive.org مباشرة، على سيرفرات GitHub
# - المنشورات الجديدة أولًا، وبعدها يكمل القديمة لين يخلص الوقت
# - الصوت يتصغّر لجودة المحاضرات الواضحة، والفيديو لجودة 720
# - أي كتاب جديد ينضاف لـ new-books.json في قسمه المناسب
# الناتج: media.json و new-books.json في نفس المستودع، والموقع يقرأها مباشرة
import asyncio, json, os, re, subprocess, time, unicodedata, shutil
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo, DocumentAttributeFilename
import internetarchive as ia
import fitz

CH = 'kotobduraid'
BASE_LAST = 18128          # آخر منشور كان في أرشيف الموقع الأصلي
BUDGET = float(os.environ.get('BUDGET_MIN', '320')) * 60
T0 = time.time()
TMP = '/tmp/dm'; os.makedirs(TMP, exist_ok=True)
J = lambda f, d: json.load(open(f, encoding='utf-8')) if os.path.exists(f) else d
man = J('media.json', {}); newb = J('new-books.json', []); st = J('state.json', {'last': BASE_LAST})
titles = J('titles.json', [])
IA_CFG = {'s3': {'access': os.environ['IA_ACCESS'], 'secret': os.environ['IA_SECRET']}}
sess = ia.get_session(config=IA_CFG)

CATS = [
  ('النطق الصحيح والتجويد', r'تجويد|الحرف القرآني|حروف القرآن|ضبط|المتشابهات|خواتيم|أحزاب|التلاوة|احفظ القرآن|إحفظ القرآن'),
  ('تدبر القرآن', r'القرآن|القُرآن|تدبر|آيات|الفاتحة|سورة|السور|التبيان|آل عمران|عم يتساءلون|الإعجاز|يا بني|آية'),
  ('السيرة النبوية', r'السيرة|النبي|النبوّة|النبوة|حديث|خير البرية|محمد'),
  ('العقيدة والتوحيد', r'توحيد|لا إله إلا الله|نشرك|أسمائه|أسماء الله|القضاء والقدر|الأصنام|إبليس|الجنة|الموت|الوحي'),
  ('تزكية النفس', r'القلب|القلوب|التوبة|الذنوب|النية|الدعاء|المناجاة|الأنا|النفس|نفسي|الحزن|الظن|الصلاة|الطهارة'),
  ('الأسرة والتربية', r'الأب|الأم|بنيتي|المراهق|زواج|زوجة|الحجاب|المرأة|طلاق|الأبناء|المربي|المربِّي|تربية'),
  ('طلب العلم والدعوة', r'العلم|طالب|الداعية|منابر|المتعلمين|القراءة|يقرأ|أقرأ|كتبي|رسائل'),
]
DEFAULT = 'أخلاق ومواعظ'

def log(*a): print(f'[{(time.time()-T0)/60:5.1f}m]', *a, flush=True)
def save():
    for f, d in (('media.json', man), ('new-books.json', newb), ('state.json', st)):
        json.dump(d, open(f, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
def push(msg):
    save()
    subprocess.run('git add media.json new-books.json state.json && git -c user.name=duraid-sync -c user.email=sync@users.noreply.github.com commit -qm "%s" && git push -q' % msg, shell=True)

def norm(t):
    t = unicodedata.normalize('NFC', t or '')
    t = re.sub(r'[ً-ْـ]', '', t); t = re.sub('[أإآ]', 'ا', t).replace('ة', 'ه').replace('ى', 'ي')
    t = re.sub(r'(للطبع|الاصلي|نسخه|نهائي)', '', t); return re.sub(r'[^\w]|_|\d', '', t)

def kind(m):
    if m.voice: return 'a', 'voice.ogg'
    d = m.document
    if not d: return None
    name = next((a.file_name for a in d.attributes if isinstance(a, DocumentAttributeFilename)), '') or ''
    mt = d.mime_type or ''
    if any(isinstance(a, DocumentAttributeAudio) for a in d.attributes) or mt.startswith('audio/'): return 'a', name
    if any(isinstance(a, DocumentAttributeVideo) for a in d.attributes) or mt.startswith('video/'): return 'v', name
    if mt == 'application/pdf' or name.lower().endswith('.pdf'): return 'f', name
    return None

def shrink(path, k, voice):
    if k == 'f' or voice: return path
    out = path + ('.m4a' if k == 'a' else '.mp4')
    if k == 'a': cmd = ['ffmpeg', '-v', 'error', '-y', '-i', path, '-vn', '-ac', '1', '-c:a', 'aac', '-b:a', '48k', '-movflags', '+faststart', out]
    else: cmd = ['ffmpeg', '-v', 'error', '-y', '-i', path, '-vf', "scale=-2:'min(720,ih)'", '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '28',
                 '-c:a', 'aac', '-b:a', '64k', '-ac', '1', '-movflags', '+faststart', out]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode or not os.path.exists(out) or os.path.getsize(out) >= os.path.getsize(path):
        if os.path.exists(out): os.remove(out)
        return path
    os.remove(path); return out

def upload(path, k, remote):
    num = int(re.sub(r'[^0-9]', '', remote.split('.')[0]) or 0)
    item = 'duraid-almousili-%s-%02d' % ({'a': 'audio', 'v': 'video', 'f': 'pdf', 'c': 'covers'}[k], num // 1000)
    md = {'title': 'مكتبة دريد الموصلي', 'mediatype': {'a': 'audio', 'v': 'movies'}.get(k, 'texts'),
          'collection': {'a': 'opensource_audio', 'v': 'opensource_movies'}.get(k, 'opensource'), 'language': 'ara'}
    for i in range(6):
        try:
            r = ia.upload(item, {remote: path}, metadata=md, config=IA_CFG, queue_derive=False, retries=8, retries_sleep=20, verify=False)
            if all(x.status_code == 200 for x in r): return f'https://archive.org/download/{item}/{remote}'
        except Exception as e: log('upload retry', remote, e)
        time.sleep(30 * (i + 1))
    raise RuntimeError('upload failed ' + remote)

def add_book(path, fname, caption, mid):
    title = re.sub(r'\.pdf$', '', fname or '', flags=re.I).replace('_', ' ').strip()
    title = re.sub(r'^\d+\s*-\s*', '', title); title = re.sub(r'\s+(1 1|1|الأصلي|للطبع|اسود|دريد|\(1\))$', '', title).strip()
    if len(re.findall(r'[ء-ي]', title)) < 3: title = (caption or '').strip().split('\n')[0][:90] or 'كتاب جديد'
    if any(norm(t) == norm(title) for t in titles + [b['title'] for b in newb]): return
    doc = fitz.open(path); pg = doc[0]; z = 420 / max(pg.rect.width, 1)
    cv = os.path.join(TMP, f'c{mid}.jpg'); pg.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False).save(cv, jpg_quality=72)
    sample = ''.join(doc[i].get_text() for i in range(min(doc.page_count, 6)))
    n = 167 + len(newb) + 1
    b = {'id': '%03d' % n, 'n': n, 'title': title, 'cat': next((c for c, rx in CATS if re.search(rx, title + ' ' + (caption or '')[:200])), DEFAULT),
         'series': None, 'part': None, 'pages': doc.page_count, 'size': os.path.getsize(path),
         'text': len(re.findall(r'[ء-ي]', sample)) > 200, 'big': False, 'msg': mid}
    doc.close()
    b['cover'] = upload(cv, 'c', f'{mid}.jpg'); os.remove(cv)
    newb.append(b); log('new book', b['id'], b['cat'], title)

async def handle(client, m, k, name):
    path = await client.download_media(m, file=os.path.join(TMP, str(m.id)))
    if k == 'f' and m.id > BASE_LAST:
        cap = m.message
        if not cap:
            near = await client.get_messages(CH, ids=[m.id - 1, m.id + 1]); cap = next((x.message for x in near if x and x.message), '')
        await asyncio.to_thread(add_book, path, name, cap, m.id)
    path = await asyncio.to_thread(shrink, path, k, name == 'voice.ogg')
    ext = os.path.splitext(path)[1] if path.endswith(('.m4a', '.mp4')) else (os.path.splitext(name)[1].lower() or {'a': '.mp3', 'v': '.mp4', 'f': '.pdf'}[k])
    url = await asyncio.to_thread(upload, path, k, f'{m.id}{ext}')
    man[str(m.id)] = {'k': k, 'u': url, 's': os.path.getsize(path), 'n': name}
    for b in newb:
        if b.get('msg') == m.id: b['url'] = url
    os.remove(path)

async def main():
    client = TelegramClient(StringSession(os.environ['TG_SESSION']), int(os.environ['TG_API_ID']), os.environ['TG_API_HASH'],
                            timeout=30, request_retries=10, connection_retries=20, flood_sleep_threshold=600)
    await client.connect()
    new = [m async for m in client.iter_messages(CH, min_id=st['last'])]
    todo = [(m, *kind(m)) for m in sorted(new, key=lambda m: m.id) if kind(m)]
    if new: st['last'] = max(m.id for m in new)
    if not st.get('backfill_done') and time.time() - T0 < BUDGET - 1800:
        old = [(m, *kind(m)) async for m in client.iter_messages(CH, max_id=BASE_LAST + 1) if kind(m) and str(m.id) not in man]
        log('backfill left', len(old)); todo += old
        if not old: st['backfill_done'] = True
    todo = [t for t in todo if str(t[0].id) not in man]
    log('todo', len(todo))
    done = 0
    for m, k, name in todo:
        if time.time() - T0 > BUDGET: log('time budget reached'); break
        try:
            await handle(client, m, k, name); done += 1
            log('ok', m.id, k, name[:50])
        except Exception as e: log('ERR', m.id, e)
        for f in os.listdir(TMP): os.remove(os.path.join(TMP, f))
        if done and done % 15 == 0: push(f'media +{done}')
    await client.disconnect()
    push(f'sync {done}')

asyncio.run(main())
