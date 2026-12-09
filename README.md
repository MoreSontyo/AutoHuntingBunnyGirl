# イルルカSP バニーガール周回ボット（iPad + キャプボ + Raspberry Pi 4B）

```
iPad ─USB-Cハブ─┬─ HDMI ──> キャプボ ──> ゲーミングPC（pc/ : 画像判定・状態機械）
                ├─ USB-A ─> Pi 4B の USB-C（USBマウスとして認識）  ↑ LAN/Wi-Fi で命令
                └─ PD ────> 充電器
```

## 1. 配線と電源（Pi 4B の注意点）

Pi 4B は **USB-C（電源ポート）が USB Gadget 用のポート** です。ハブの USB-A から「USB-A → USB-C ケーブル」で Pi に挿すと、データも電源もここを通ります。

- まずはこのまま試す（ハブに PD 充電器をつなぐと USB-A の給電に余裕が出やすい）。
  Pi で `vcgencmd get_throttled` が `throttled=0x0` 以外なら電力不足です（Pi の赤ランプが消えるのも電圧不足のサイン）。
  - PD 入力の**ない**ハブだと iPad のバッテリーから給電することになり、`0x50005`（電圧不足）になりました。
    **PD 入力付きのハブを iPad 側に使い、そこに充電器をつなぐ**と `0x0` になりました。
  - 電圧不足だと SSH が切れる・USB の動作が不安定になるので、調整は `0x0` を確認してから行うこと。
- Pi の USB-A（四角い4つ）は iPad とはつなげません（ホスト専用）。iPad とつなぐのは必ず USB-C です。
- 電力不足 / iPad が「アクセサリの電力が大きすぎます」と出す場合は、**USB-C 電源/データ分離アダプタ**（Pi 4 の OTG 用として売っているもの）を使い、電源は別の 5V 3A アダプタから入れてください。
  GPIO の 5V ピンから給電する方法もありますが、その場合は USB ケーブル側の 5V（VBUS）を必ず切ってください（逆流防止）。

## 2. Pi 側のセットアップ

```bash
# 1) USB を device モードに
echo "dtoverlay=dwc2,dr_mode=peripheral" | sudo tee -a /boot/firmware/config.txt
sudo reboot

# 2) ファイル配置とサービス登録
sudo mkdir -p /opt/iruruka
sudo cp pi/setup_gadget.sh pi/hid_server.py /opt/iruruka/
sudo chmod +x /opt/iruruka/setup_gadget.sh
sudo cp pi/iruruka-hid.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now iruruka-hid
journalctl -u iruruka-hid -f   # "listen 0.0.0.0:5555" が出れば OK
```

iPad につなぐと画面にポインタ（丸）が出ます。
`/dev/hidg0` = 相対マウス、`/dev/hidg1` = 絶対座標ポインタ です。

> ポート 5555 は認証なしです。家の LAN 内だけで使ってください。

## 3. PC 側のセットアップ（Windows）

```bat
cd pc
pip install -r requirements.txt
copy config.example.json config.json
```

`config.json` の `capture.device`（キャプボの番号。0,1,2… で試す）と `hid.host`（Pi の IP か `raspberrypi.local`）を設定します。

- DSHOW の番号は「内蔵カメラ → キャプボ → OBS 仮想カメラ」のように並ぶことが多いです（MiraBox Capture は 1 でした）。
  デバイス名は PowerShell の `Get-PnpDevice -PresentOnly -Class Camera` で確認できます。
- 1080p で 5fps しか出ない場合は MJPG が効いていません。`capture.py` は解像度・fps の**後**に FOURCC を設定しています（先に設定すると YUY2 に戻ります）。
- Windows の「インターネット接続の共有」で Pi にアドレスを配っている場合、Pi は `192.168.137.x` になり、`raspberrypi.local` では見つからないことがあります。`arp -a` で確認して IP を書いてください。

iPad 側: **自動ロック = なし**、画面の明るさ固定（自動調整オフ）、通知はおやすみモードで止めておくと誤判定が減ります。

## 4. 調整の手順（この順でやる）

| 手順 | コマンド | 内容 |
|---|---|---|
| ① | `python tools/calibrate.py screen` | 映像内の iPad 画面範囲を選ぶ |
| ② | `python tools/calibrate.py taptest` | 映像をクリック → 同じ場所がタップされるか確認（`hid.mode: "abs"`） |
| ②' | `python tools/calibrate.py rel` | ②がずれる／効かない場合は `mode: "rel"` にして倍率を測る → もう一度 taptest |
| ③ | `python tools/grab_tool.py` | タップ座標の確認（クリック）、アンカーとバニーのテンプレート切り出し（c キー） |
| ④ | `python tools/inspect_live.py` | アンカーのスコアとバニー検出をリアルタイム確認して閾値を決める |
| ⑤ | `python run.py --max-steps 4 --shots` | 1 周だけ実際に動かし、到着・向き変更の画面を `logs/views/` に保存して確認 |
| ⑥ | `python run.py --show` | 本番。止めるときは q キー / Ctrl+C / `pc/STOP` ファイルを作る |

`run.py` はさいごのカギの世界にいる状態から始めます（最初の行き先 = てんくう）。途中から始めるときは `--start 1`（死者の城）のように route の番号を指定します。

### ③ テンプレートの作り方（`pc/templates/`、git には入れない）
- **アンカー**（`anchor_*.png`）: その画面でしか出ない固定 UI。`anchors` に `region` と一緒に書きます。
  - `field`: フィールド右下のルーラボタン（ルーラ一覧や会話中も映るので、他のアンカーが無いときだけフィールドとみなす）
  - `rula_list`: ルーラ一覧の見出し
  - `message`: 会話ウィンドウの角 / `yesno`: 「いいえ」ボタン（「はい」は光るので不向き）
  - `battle_command`: 戦闘の「戦う」ボタン / `talk`: 近づくとスティック中央に出る話しかけアイコン
- **景色**（`view_*.png`）: 到着地点・向きを変えた後の景色。`views` に書き、ルートの `view` / `view_after` / `turn` で使います。
  ゲーム内の昼夜で色が変わるので、`view_kaze*.png` のように**昼・夕方・夜の複数枚**を置くと一番合うもので判定します（`"gray": true` で白黒比較も可）。
- **バニーガール**（`bunny/shisha_*.png`, `bunny/kaze_*.png`）: 地点ごとに、実映像から向き・コマ違いを数枚。
  地点ごとに `searches` の `region`（探す範囲）と `scale` を決めます（風の塔は遠くて小さいので `scale: 1.0`）。

### ④ 閾値の決め方
- バニーがいるときのスコアと、いないときのスコアを見て、その間に置きます（録画で確認した値: いる 0.77〜1.0 / いない 〜0.53 → 0.7）。
- 実行中、閾値に少し届かなかった画面は `logs/near_miss/`、検出した画面は `logs/detections/`、景色が想定と違った画面は `logs/views/` に保存されます。
  見逃しがあれば near_miss の画像からテンプレートを追加してください。

### ルートの書き方（`route`）
```json
{ "name": "死者の城", "rula": ["this", 704],          // タブ（this=この世界で移動 / other=異世界に移動）と行の y
  "actions": [ { "turn": { "view": "shisha_left", "dx": 60, "hold": 0.06 } } ],
  "view_after": "shisha_left", "search": "shisha" }
{ "name": "さいごのカギの世界", "rula": ["other", 650], "home": true }   // 戦闘後に戻る地点
```
- ルーラ一覧の行は y=326 から 54 ずつ下。行をタップすると同じ行の右側（`rula_decide_x`）に「決定」が出ます。
- `turn` はカメラボタンを中心から `dx` だけドラッグして少しずつ回し、景色 `view` が一致したら止めます。
  **このゲームのカメラ操作は反転**なので、左を向くには右（`dx > 0`）へドラッグします。
- `actions` には `tap`（`hold` で長押し）/ `swipe` / `sleep` / `wait`（アンカー名）も書けます。

## 5. 動作の流れと安全装置

1. ルーラ: フィールドを確認 → ルーラボタン → タブ → 行 → 決定。
   旧フィールドが数秒残ったあと白くなる（field が消える）のを待ち、新フィールドが `field_stable` 秒続いたら到着。
2. 景色の確認（違えば `logs/views/` に保存して警告）→ `actions`（向きを変えるなど）
3. `search` がある地点では数フレーム探索し、2/4 フレーム以上で見つかったら確定
4. 接近: スティックを短く倒す → 離して確認、を繰り返す（相手は直前フレームの切り抜きで追跡）。
   話しかけアイコンが出たらスティック中央をタップ
5. 会話・戦闘: 「はい」→「戦う」→ 結果画面・会話はタップで送る。戦闘が始まるまでは途中でフィールドが一瞬見えても待つ
6. 戦闘があったら `home`（さいごのカギの世界）へルーラして先頭から。なければ次の地点へ

- フィールドに戻れないときは会話・戦闘・ルーラ一覧を自動で片付け、最大 3 回でだめなら**安全停止**
- iPad の画面が消えている（自動ロック）ときは、タップせずにすぐ停止
- ログは `logs/bot.log`（10 周ごとに統計）

## 6. よくあるつまずき

- **ポインタは合うのにタップが効かない／長押し扱いになる／ゲームが指でも触れなくなる**:
  iPadOS は**絶対座標ポインタのボタン解放を受け付けません**（押しっぱなし扱いになり、ホーム画面なら長押しメニュー→編集モードになる）。
  そのため `hid.click_via: "rel"`（既定）で、**移動は絶対座標・クリックは相対マウス**から送っています。`click_via` を `"abs"` にしないでください。
  押しっぱなしになってしまったら、Pi で `sudo systemctl restart iruruka-hid`（USB 再接続）で解除できます。
- **Ctrl+C で止めたツールのプロセスが残る**: キャプボを閉じずに終わると MiraBox のドライバ解放待ちで固まります。`capture.py` は終了時に必ず閉じるようにしてあります。ウィンドウ系ツールは Esc / q で終了するのが確実です。
- **abs モードでポインタが動かない／変な位置に行く**: iPadOS が絶対座標デバイスを受け付けていない可能性があります。`mode: "rel"` に切り替えて ②' の手順を行ってください。
- **rel モードでずれる**: `rel_step` を小さく（4 など）、`rel_interval` を大きく（0.01 など）すると加速の影響が減ります。iPad の「設定 > アクセシビリティ > ポインタコントロール > 軌跡の速さ」も固定のまま変えないでください。
- **ポインタが映像に映らない**: calibrate rel ができないので、taptest で実際にボタンが押されるかを見ながら `rel_gain` を手で調整してください。
- **スティック操作で動かない**: `ui.stick_center` / `stick_radius` を実際のゲームの操作に合わせてください。
- **向きが合わない（`カメラ回転: ... に合わない`）**: ログの「推移」に回すたびの一致度が出ます。ピークが閾値に届かないなら、その時間帯の景色を `view_*` に 1 枚追加してください。
