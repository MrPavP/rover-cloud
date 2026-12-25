import os,time,secrets,threading
from collections import OrderedDict,deque
from datetime import datetime,timezone,timedelta
from flask import request,session,g,render_template_string,redirect,abort
from werkzeug.security import generate_password_hash,check_password_hash
import re
guard=threading.Lock()
people=OrderedDict()
guests={}
failures=deque(maxlen=2000)
started=time.time()
key=os.getenv('ADMIN_KEY','')
password=os.getenv('ADMIN_PASSWORD','')
def check(a,b):
    return secrets.compare_digest(a.encode(),b.encode())

def permit(name,pw):
    with guard:record=guests.get(name)
    return bool(record and check_password_hash(record,pw))

def visit(name):
    now=time.time()
    if 'sid' not in session or session.get('name')!=name:
        session['sid']=secrets.token_hex(16)
        session['name']=name
    g.sid=session['sid']
    ua=request.user_agent.string
    device=next((x for x in ['iPhone','iPad','Android','Windows','Macintosh','Linux'] if x in ua),'Другое')
    browser=next((b for a,b in [('Edg','Edge'),('OPR','Opera'),('Firefox','Firefox'),('FxiOS','Firefox'),('CriOS','Chrome'),('Chrome','Chrome'),('Safari','Safari')] if a in ua),'Другой')
    with guard:
        sid=g.sid
        if sid not in people or now-people[sid]['last']>86400:
            people[sid]=dict(name=name,device=device,browser=browser,first=now,opens=0,count=0,size=0)
        row=people[sid]
        row['last']=now
        if request.path=='/' and request.method=='GET': row['opens']+=1
        people.move_to_end(sid)
        while len(people)>500:people.popitem(last=False)

def completed(j):
    with guard:
        row=people.get(j.get('sid'))
        if row:
            row['count']+=1
            row['size']+=j['total']

def failed():
    with guard: failures.append(time.time())

def clean():
    with guard:
        for sid in list(people):
            if people[sid]['last']<time.time()-86400:del people[sid]
        while failures and failures[0]<time.time()-86400:failures.popleft()

def clock(t):return datetime.fromtimestamp(t,timezone(timedelta(hours=3))).strftime('%d.%m %H:%M')
def setup(app):
    app.secret_key=secrets.token_bytes(32)
    app.config.update(SESSION_COOKIE_SECURE=True,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax')
    with app.open_resource('admin.html','r') as f: page=f.read()
    @app.route('/admin',methods=['GET','POST'])
    def panel():
        if len(key)<24 or not password:abort(404)
        now=time.time()
        admin=session.get('admin',0)>now
        csrf=session.setdefault('csrf',secrets.token_urlsafe(24))
        msg=''
        if request.method=='POST':
            if not check(request.form.get('csrf',''),csrf):abort(403)
            op=request.form.get('op')
            name=request.form.get('name','').strip()
            pw=request.form.get('password','')
            if op=='login':
                if name=='pavel' and check(pw,password) and check(request.form.get('key','').strip(),key):
                    session.clear()
                    session['admin']=now+43200
                    return redirect('/admin',303)
                failed()
                msg='Проверьте логин, пароль и ключ.'
            elif not admin:abort(403)
            elif op=='logout':
                session.clear()
                return redirect('/admin',303)
            elif op=='add':
                if not re.fullmatch('[a-zA-Z0-9_-]{3,24}',name) or name.lower() in ('rover','pavel') or not 10<=len(pw)<=100:
                    msg='Логин 3–24 латинских символа или цифры. Пароль 10–100 символов.'
                elif len(guests)>=20 or name in guests:msg='Имя занято или достигнут лимит гостей.'
                else:
                    hashed=generate_password_hash(pw,method='pbkdf2:sha256:600000')
                    with guard:guests[name]=hashed
                    return redirect('/admin',303)
            elif op=='remove':
                with guard:guests.pop(name,None)
                return redirect('/admin',303)
        if not admin:return render_template_string(page,admin=False,csrf=csrf,msg=msg)
        clean()
        with guard:
            rows=[dict(v,short=k[:6],online=now-v['last']<90) for k,v in reversed(people.items())]
            names=sorted(guests)
            errors=len(failures)
        return render_template_string(page,admin=True,rows=rows,names=names,csrf=csrf,msg=msg,
           online=sum(r['online'] for r in rows),count=sum(r['count'] for r in rows),
           clock=clock,started=started,errors=errors)
