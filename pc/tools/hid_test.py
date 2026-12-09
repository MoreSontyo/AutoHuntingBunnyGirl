"""Pi の HID サーバーの疎通確認（相対マウスで四角形 → 絶対座標で中央・角へ移動）。

  python tools/hid_test.py <Pi の IP>
"""
import json, socket, sys, time
host = sys.argv[1]
s = socket.create_connection((host, 5555), timeout=5)
f = s.makefile("rwb")
def send(o):
    f.write((json.dumps(o) + "\n").encode()); f.flush()
    r = json.loads(f.readline()); print(r); return r
send({"cmd": "ping"})
print("[1] 相対マウス: 四角形")
for dx, dy in [(300,0),(0,300),(-300,0),(0,-300)]:
    send({"cmd":"rel","dx":dx,"dy":dy,"step":6,"interval":0.006}); time.sleep(0.4)
print("[2] 絶対座標: 中央→左上→右下→中央")
for x, y in [(16384,16384),(3000,3000),(29767,29767),(16384,16384)]:
    send({"cmd":"abs","x":x,"y":y}); time.sleep(1.0)
send({"cmd":"release"})