import os, secrets, tempfile, time, threading, subprocess as sp, json, shutil, re
from pathlib import Path
from flask import Flask, request, send_file, Response, abort
from concurrent.futures import ThreadPoolExecutor

app=Flask(__name__,static_folder=None)
app.config['MAX_CONTENT_LENGTH']=100*1024**2
password=os.environ['ROVER_PASSWORD'].encode()
if len(password)<16: raise RuntimeError('Set ROVER_PASSWORD (16+ characters)')
root=Path(tempfile.mkdtemp(prefix='rover-'))
jobs={}
lock=threading.Lock()
pool=ThreadPoolExecutor(1)
@app.before_request
def auth():
    if request.path=='/health':return 'OK'
    a=request.authorization
    if not a or a.type!='basic' or a.username!='rover' or not secrets.compare_digest((a.password or '').encode(),password):
        return Response('Rover',401,{'WWW-Authenticate':'Basic realm="Rover", charset="UTF-8"'})
    if request.method=='POST' and request.headers.get('X-Rover')!='1':abort(403)
@app.after_request
def secure(r):
    r.headers.update({'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY'})
    return r
@app.get('/')
def home():return send_file('index.html')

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
        if not 0<sec<=600 or v['width']*v['height']>4096*2160:
            j['status']='!Максимум 10 минут и 4K'
            return
        vf='scale=640:480:force_original_aspect_ratio='+('decrease:flags=bicubic,pad=640:480:(ow-iw)/2:(oh-ih)/2:black' if mode=='fit' else 'increase:flags=bicubic,crop=640:480')+',setsar=1'
        if v.get('color_transfer') in ('smpte2084','arib-std-b67'):
            vf='zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p,'+vf
        cmd=['ffmpeg','-nostdin','-v','error','-progress','pipe:1','-nostats','-filter_threads','1','-threads','1','-protocol_whitelist','file','-format_whitelist',formats,'-i',str(src),'-map','0:V:0','-map','0:a:0?','-vf',vf]
        cmd+='-r 2997/100 -c:v libxvid -vtag DX50 -pix_fmt yuv420p -b:v 620863 -maxrate 900000 -bufsize 1800000 -bf 0 -g 30 -qmin 2 -qmax 8 -me_quality 6 -threads 1'.split()
        if audio:cmd+='-c:a libmp3lame -b:a 160k -ar 48000 -ac 2 -reservoir 1 -write_xing 0 -shortest'.split()
        run(cmd+['-t','600','-f','avi',str(dst)],j,900,sec)
        src.unlink()
        j['status']='Проверка'
        r=probe(dst,j)
        wanted=dict(codec_name='mpeg4',codec_tag_string='DX50',width=640,height=480,pix_fmt='yuv420p',has_b_frames=0,r_frame_rate='2997/100')
        if not wanted.items()<=r['streams'][0].items() or float(r['format']['duration'])<sec-max(1,sec*.01):raise ValueError()
        if audio and not dict(codec_name='mp3',sample_rate='48000',channels=2,bit_rate='160000').items()<=r['streams'][1].items():raise ValueError()
        run(['ffmpeg','-nostdin','-v','error','-xerror','-threads','1','-i',str(dst),'-map','0','-f','null','-'],j,180)
        j['status']='OK'
    except Exception:
        j['status']='!Остановлено' if j['stop'] else '!Ошибка обработки. Проверьте формат и длину видео.'
    finally:
        src.unlink(missing_ok=True)
        if j['status']!='OK':dst.unlink(missing_ok=True)
        j['expiry']=time.monotonic()+900

@app.route('/<action>/<key>',methods=['GET','POST'])
def api(action,key):
    if not re.fullmatch('[a-f0-9]{32}',key):abort(404)
    d=root/key
    if action in ('fit','fill') and request.method=='POST':
        if not request.content_length or request.content_length>app.config['MAX_CONTENT_LENGTH']:return 'До 100 МБ',413
        with lock:
            if key in jobs or len(jobs)>=20:return 'Очередь заполнена',429
            jobs[key]=j=dict(status='В очереди',stop=False,proc=None,expiry=float('inf'))
        try:
            d.mkdir()
            with (d/'input').open('xb') as f:shutil.copyfileobj(request.stream,f,128*1024)
            pool.submit(convert,d,j,action)
        except Exception:
            shutil.rmtree(d,ignore_errors=True)
            with lock:jobs.pop(key,None)
            raise
        return 'OK'
    j=jobs.get(key)
    if not j:return 'Срок хранения истёк',404
    if action=='status':return Response(j['status'],mimetype='text/plain')
    if action=='stop' and request.method=='POST':
        j['stop']=True
        p=j['proc']
        if p:p.kill()
        return 'OK'
    if action=='avi' and j['status']=='OK':return send_file(d/'video.avi',as_attachment=True,download_name='Rover_'+key[:8]+'.avi')
    abort(404)

def clean():
    while True:
        time.sleep(5)
        with lock:
            for k,j in list(jobs.items()):
                if j['expiry']<=time.monotonic():
                    shutil.rmtree(root/k,ignore_errors=True)
                    del jobs[k]
threading.Thread(target=clean,daemon=True).start()
