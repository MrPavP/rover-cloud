import os, secrets, tempfile, time, threading, subprocess as sp, json, shutil, re
from pathlib import Path
from flask import Flask, request, send_file, Response, abort, g
from concurrent.futures import ThreadPoolExecutor

import admin
app=Flask(__name__,static_folder=None)
admin.setup(app)
CHUNK_SIZE=8*1024**2
app.config['MAX_CONTENT_LENGTH']=CHUNK_SIZE+1024**2
MAX_FILE=1024**3
password=os.environ['ROVER_PASSWORD'].encode()
if not password: raise RuntimeError('Set ROVER_PASSWORD')
root=Path(tempfile.mkdtemp(prefix='rover-'))
jobs={}
lock=threading.Lock()
pool=ThreadPoolExecutor(1)
@app.errorhandler(413)
def too_large(error):
    return Response('Ошибка размера загрузки. Обновите страницу и выберите файл до 1 ГБ.',413,mimetype='text/plain')

@app.before_request
def auth():
    if request.endpoint in ('panel','ydin','horse_photo'):return
    if request.path=='/health':return 'OK'
    a=request.authorization
    if not a or a.type!='basic' or not (secrets.compare_digest((a.password or '').encode(),password) if a.username=='rover' else admin.permit(a.username,a.password or '')):
        if a: admin.failed()
        return Response('Rover',401,{'WWW-Authenticate':'Basic realm="Rover", charset="UTF-8"'})
    if request.path=='/' or request.path=='/presence' or request.endpoint=='api':admin.visit(a.username)
    if request.method=='POST' and request.headers.get('X-Rover')!='1':abort(403)
@app.after_request
def secure(r):
    r.headers.update({'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY'})
    return r
@app.get('/presence')
def presence():return '',204
@app.get('/')
def home():return send_file('index.html')
@app.get('/ydin',strict_slashes=False)
def ydin():
    return Response(Path(__file__).with_name('ydin.html').read_text(encoding='utf-8'),headers={'X-Robots-Tag':'noindex, nofollow'},mimetype='text/html')

@app.get('/ydin/horse.jpg')
def horse_photo():
    return send_file('horse.jpg',mimetype='image/jpeg')


formats='mov,mp4,m4a,3gp,3g2,mj2,avi,matroska,webm,mpeg,mpegts,flv,asf'
def run(args,j,timeout=600,seconds=0):
    with sp.Popen(args,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.DEVNULL,text=True) as p:
        j['proc']=p
        timer=threading.Timer(timeout,p.kill)
        timer.start()
        try:
            if j['stop']:p.kill()
            if seconds:
                for line in p.stdout:
                    if line.startswith('out_time_us=') and line[12:].strip().isdigit():
                        j['status']=str(min(99,int(int(line[12:])/seconds/10000)))+'%'
            out=p.stdout.read()
            if p.wait()!=0 or j['stop']:raise ValueError()
            return out
        finally:
            timer.cancel()
            j['proc']=None
            if p.poll() is None:p.kill()

def probe(path,j):
    return json.loads(run(['ffprobe','-v','error','-protocol_whitelist','file','-format_whitelist',formats,'-show_streams','-show_format','-of','json',str(path)],j,30))
def convert(d,j,mode):
    src=d/'input'
    dst=d/'video.avi'
    try:
        j['status']='Анализ'
        data=probe(src,j)
        v=next(x for x in data['streams'] if x['codec_type']=='video' and not x.get('disposition',{}).get('attached_pic'))
        audio=any(x['codec_type']=='audio' for x in data['streams'])
        sec=float(data['format']['duration'])
        if not 0<sec<=7200 or v['width']*v['height']>4096*2160:
            j['status']='!Максимум 120 минут и 4K'
            return
        vf='scale=640:480:force_original_aspect_ratio='+('decrease:flags=bicubic,pad=640:480:(ow-iw)/2:(oh-ih)/2:black' if mode=='fit' else 'increase:flags=bicubic,crop=640:480')+',setsar=1'
        if v.get('color_transfer') in ('smpte2084','arib-std-b67'):
            vf='zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p,'+vf
        cmd=['ffmpeg','-nostdin','-v','error','-progress','pipe:1','-nostats','-filter_threads','1','-threads','1','-protocol_whitelist','file','-format_whitelist',formats,'-i',str(src),'-map','0:V:0','-map','0:a:0?','-vf',vf]
        cmd+='-r 2997/100 -c:v libxvid -vtag DX50 -pix_fmt yuv420p -b:v 620863 -maxrate 900000 -bufsize 1800000 -bf 0 -g 30 -qmin 2 -qmax 8 -me_quality 6 -threads 1'.split()
        if audio:cmd+='-c:a libmp3lame -b:a 160k -ar 48000 -ac 2 -reservoir 1 -write_xing 0 -shortest'.split()
        run(cmd+['-t','7200','-f','avi',str(dst)],j,21600,sec)
        src.unlink()
        j['status']='Проверка'
        r=probe(dst,j)
        wanted=dict(codec_name='mpeg4',codec_tag_string='DX50',width=640,height=480,pix_fmt='yuv420p',has_b_frames=0,r_frame_rate='2997/100')
        if not wanted.items()<=r['streams'][0].items() or float(r['format']['duration'])<sec-max(1,sec*.01):raise ValueError()
        if audio and not dict(codec_name='mp3',sample_rate='48000',channels=2,bit_rate='160000').items()<=r['streams'][1].items():raise ValueError()
        run(['ffmpeg','-nostdin','-v','error','-xerror','-threads','1','-i',str(dst),'-map','0','-f','null','-'],j,3600)
        admin.completed(j)
        j['status']='OK'
    except Exception:
        j['status']='!Остановлено' if j['stop'] else '!Ошибка обработки. Проверьте формат и длину видео.'
    finally:
        src.unlink(missing_ok=True)
        if j['status']!='OK':dst.unlink(missing_ok=True)
        j['expiry']=time.monotonic()+1800

@app.route('/<action>/<key>',methods=['GET','POST'])
def api(action,key):
    if not re.fullmatch('[a-f0-9]{32}',key):abort(404)
    d=root/key
    if action in ('fit','fill') and request.method=='POST':
        size=request.content_length or 0
        total=request.headers.get('X-Total',size,type=int)
        offset=request.headers.get('X-Offset',0,type=int)
        if not 0<size<=CHUNK_SIZE or not 0<=offset<offset+size<=total<=MAX_FILE:
            return 'Максимальный размер файла — 1 ГБ',413
        with lock:
            j=jobs.get(key)
            if j is None:
                if offset:return 'Загрузка истекла',409
                if len(jobs)>=20:return 'Очередь заполнена',429
                if shutil.disk_usage(root).free<total+1024**3:return 'Недостаточно места на сервере',507
                d.mkdir()
                jobs[key]=j=dict(sid=g.sid,status='Загрузка',stop=False,proc=None,expiry=float('inf'),offset=0,total=total,mode=action,busy=False)
            if j['busy'] or j['stop'] or j['offset']!=offset or j['total']!=total or j['mode']!=action:
                return 'Повторите загрузку',409
            j['busy']=True
            j['expiry']=float('inf')
        try:
            with (d/'input').open('ab') as f:
                remaining=size
                while remaining:
                    block=request.stream.read(min(remaining,128*1024))
                    if not block: raise ConnectionError('Incomplete upload')
                    f.write(block)
                    remaining-=len(block)
            with lock:
                j['offset']+=size
                if j['stop']:
                    j['expiry']=0
                    return 'Остановлено',409
                if j['offset']==total:
                    j['status']='В очереди'
                    pool.submit(convert,d,j,action)
                else:
                    j['expiry']=time.monotonic()+900
                    j['busy']=False
        except Exception:
            j['expiry']=0
            raise
        return 'OK'
    j=jobs.get(key)
    if not j or j['expiry']<=time.monotonic():return 'Срок хранения истёк',404
    if action=='status':return Response(j['status'],mimetype='text/plain')
    if action=='stop' and request.method=='POST':
        j['stop']=True
        if not j['busy']:j['expiry']=0
        p=j['proc']
        if p:p.kill()
        return 'OK'
    if action=='avi' and j['status']=='OK':return send_file(d/'video.avi',as_attachment=True,download_name='Rover_'+key[:8]+'.avi')
    abort(404)

def clean():
    while True:
        time.sleep(5)
        admin.clean()
        with lock:
            for k,j in list(jobs.items()):
                if j['expiry']<=time.monotonic():
                    shutil.rmtree(root/k,ignore_errors=True)
                    del jobs[k]
threading.Thread(target=clean,daemon=True).start()
