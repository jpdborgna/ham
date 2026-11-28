import socket,time,sys
def conn():
    s=socket.create_connection(("127.0.0.1",8123),3); time.sleep(0.3); s.settimeout(0.5)
    b=b""
    try:
        while True: b+=s.recv(4096)
    except socket.timeout: pass
    return s,b
def ask(s,data,wait=0.6):
    s.sendall(data); time.sleep(wait); b=b""
    try:
        while True:
            c=s.recv(4096)
            if not c: break
            b+=c
    except socket.timeout: pass
    return b
fails=0
def check(name,cond,got):
    global fails
    print(("PASS " if cond else "FAIL ")+name+("" if cond else "  got %r"%got)); fails+= not cond
s,banner=conn(); check("banner", b"MeshCore CLI" in banner or b"CLI" in banner, banner)
r=ask(s,b"ver\r"); check("short line reaches CLI", b"got[ver]" in r, r)
mode=sys.argv[1]
NS=(158,159,160,200,1000) if mode!="short" else (10,80,150)
for n in NS:
    r=ask(s,b"A"*n+b"\r"+b"ver\r")
    if mode in ("longlines","stack"):
        fits = n<=159
        if fits: check("%d chars: runs"%n, b"got[" in r and b"ERR: line too long" not in r and b"got[ver]" in r, r[:120])
        else: check("%d chars: ERR, nothing run, next ok"%n, b"ERR: line too long" in r and r.count(b"got[")==1 and b"got[ver]" in r, r[:160])
    else:
        check("%d chars: no crash, next ok"%n, b"got[ver]" in r, r[:120])
r=ask(s,b"ver\r\n"); check("CRLF", r.count(b"got[ver]")==1, r)
s.close()
s2,_=conn(); r=ask(s2,b"ver\r"); check("reconnect after close", b"got[ver]" in r, r)
# abrupt drop then new client
s2.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00"); s2.close()
s3,_=conn(); r=ask(s3,b"ver\r"); check("new client after reset", b"got[ver]" in r, r)
print("FAILS", fails); sys.exit(1 if fails else 0)
