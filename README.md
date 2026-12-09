# イルルカSP バニーガール周回ボット（iPad + キャプボ + Raspberry Pi 4B）

イルルカSP で、バニーガールを探して倒す周回を自動化するボットです。
キャプチャボードで iPad の画面を PC に取り込んで画像で判定し、USB マウスにした Raspberry Pi から iPad を操作します。

> [!NOTE]
> iPad Pro 11 インチ（第 3 世代）で作って動かしています。それ以外の機種での動作は確認しておらず、保証もしません。
> 画面の大きさや比率が違うと、タップする座標やテンプレート画像が合わないので、[4. 調整](#4-調整) をやり直す必要があります。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/hardware-dark.png">
  <img alt="ハードウェア構成図: iPad と USB-C ハブ、MiraBox キャプチャ、Windows PC（OpenCV・Python・Windows OCR）、LAN ハブ、Raspberry Pi 4B、PD 充電器のつながり" src="docs/hardware.png">
</picture>

## しくみ

- 画面の判定: キャプボの映像（1080p）から iPad の画面部分を切り出し、OpenCV のテンプレート照合でいまの画面（フィールド、ルーラ一覧、会話、はい/いいえ、戦闘）を見分けます。到着地点と向きは景色、現在地はミニマップ下の地名、バニーガールは姿の画像で判定します。
- 進行: `pc/iruruka/bot.py` がルートに沿って、ルーラ、向き変更、探索、話しかけ、戦闘を順に進めます。想定外の画面が出たら閉じてフィールドに戻ります。
- 操作: Pi は USB ガジェット機能で iPad にマウスとして認識されます。PC が LAN 経由（TCP 5555）で座標を送り、Pi の `pi/hid_server.py` がタップやドラッグに変えます。
- 証の記録: 戦闘後の「〇〇の証を手に入れた!」を Windows の OCR（`pc/iruruka/ocr.ps1`）で読み、ヒャドガードの証の所持数を `pc/.env` に書きます。999 個になったら止まります。

## 必要なもの

| もの | 使っているもの・条件 |
|---|---|
| iPad | iPad Pro 11 インチ（第 3 世代）。イルルカSP 入り |
| USB-C ハブ | j5create。PD 入力、HDMI 出力、USB-A があるもの |
| PD 充電器 | ハブにつなぐ。ないと Pi が電力不足になります（[1. 配線と電源](#1-配線と電源)） |
| HDMI キャプチャボード | MiraBox |
| Raspberry Pi 4B | Raspberry Pi OS |
| USB-A → USB-C ケーブル | ハブと Pi をつなぐ。データと Pi の電源を兼ねます |
| Windows PC | Python 3（3.12 で確認）。日本語の OCR が入っていること（Windows に日本語を追加していれば入っています） |
| LAN | PC と Pi が同じネットワークにいること。PC の「インターネット接続の共有」で直結でも動きます |

## 周回ルート

```mermaid
flowchart LR
  home(["さいごのカギの世界<br/>（スタート）"]) -->|ルーラ 異世界| tenkuu["てんくうのカギの世界"]
  tenkuu -->|ルーラ| shisha["死者の城<br/>左を向く"]
  shisha --> s1{"バニー<br/>いる？"}
  s1 -->|いない| kaze["風の塔<br/>左斜め前の木の下"]
  s1 -->|いる| b1["近づいて話しかける<br/>はい → たたかう"]
  b1 -->|ルーラ| kaze
  kaze --> s2{"バニー<br/>いる？"}
  s2 -->|いない| home
  s2 -->|いる| b2["近づいて話しかける<br/>はい → たたかう"]
  b2 -->|ルーラ 異世界| home
```

地点や向きの変え方は `pc/config.json` の `route` に書きます（[ルートの書き方](#ルートの書き方)）。
戦闘は「たたかう」1 回で勝てる前提です。

## ファイル構成

```
AutoHuntingBunnyGirl/
├─ pi/                       Raspberry Pi 側
│  ├─ setup_gadget.sh        USB ガジェット（相対マウス hidg0 / 絶対座標ポインタ hidg1）を作る
│  ├─ hid_server.py          TCP 5555 で PC からの命令を受けて HID に書く
│  └─ iruruka-hid.service    起動時に立ち上げる systemd サービス
├─ pc/                       Windows PC 側
│  ├─ run.py                 起動スクリプト
│  ├─ config.example.json    設定の見本（config.json にコピーして使う）
│  ├─ .env.example           ヒャドガードの証の所持数と目標の見本（.env にコピー）
│  ├─ iruruka/
│  │  ├─ bot.py              周回の本体（ルート、一時停止、現在地の判定、統計）
│  │  ├─ vision.py           テンプレート照合と追跡
│  │  ├─ capture.py          キャプボからの取り込み
│  │  ├─ hid_client.py       Pi への命令（タップ、ドラッグ、スティック）
│  │  ├─ items.py, ocr.ps1   証の読み取りと記録
│  │  └─ config.py           設定の読み込み
│  ├─ tools/                 調整用ツール
│  ├─ templates/             切り出したテンプレート画像（git には入れない）
│  └─ logs/                  ログ、統計、判定画像（git には入れない）
└─ docs/                     構成図
```

## 1. 配線と電源

Pi 4B では、電源用の USB-C ポートが USB ガジェット用のポートを兼ねています。ハブの USB-A から USB-A → USB-C ケーブルで Pi につなぐと、データも電源もここを通ります。

- 電力が足りているかは、Pi で `vcgencmd get_throttled` を実行して確認します。`throttled=0x0` 以外なら電力不足です。Pi の赤ランプが消えるのも電圧不足のサインです。
  - PD 入力のないハブだと iPad のバッテリーから給電することになり、`0x50005`（電圧不足）になりました。PD 入力付きのハブを使い、そこに充電器をつなぐと `0x0` になりました。
  - 電圧不足だと SSH が切れたり USB が不安定になったりするので、`0x0` を確認してから調整に進んでください。
- Pi の四角い USB-A ポートはホスト専用なので、iPad とはつなげません。iPad につなぐのは USB-C のほうです。
- それでも電力が足りない場合や、iPad に「アクセサリの電力が大きすぎます」と出る場合は、Pi 4 の OTG 用に売っている USB-C 電源/データ分離アダプタを使い、電源は別の 5V 3A アダプタから入れてください。
  GPIO の 5V ピンから給電する方法もありますが、その場合は逆流を防ぐため USB ケーブル側の 5V（VBUS）を切ってください。

## 2. Pi のセットアップ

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

iPad につなぐと画面に丸いポインタが出ます。`/dev/hidg0` が相対マウス、`/dev/hidg1` が絶対座標ポインタです。

> ポート 5555 には認証がありません。家の LAN の中だけで使ってください。

## 3. PC のセットアップ

```bat
cd pc
pip install -r requirements.txt
copy config.example.json config.json
```

`config.json` の `capture.device` にキャプボの番号（0, 1, 2… と試す）、`hid.host` に Pi の IP か `raspberrypi.local` を書きます。

- DSHOW の番号は「内蔵カメラ、キャプボ、OBS 仮想カメラ」の順に並ぶことが多く、MiraBox Capture は 1 でした。デバイス名は PowerShell の `Get-PnpDevice -PresentOnly -Class Camera` で見られます。
- 1080p で 5fps しか出ないときは MJPG が効いていません。FOURCC は解像度と fps を設定した後に設定する必要があり、先に設定すると YUY2 に戻ります（`capture.py` はその順にしてあります）。
- Windows の「インターネット接続の共有」で Pi にアドレスを配っていると、Pi は `192.168.137.x` になり、`raspberrypi.local` では見つからないことがあります。`arp -a` で調べて IP を書いてください。

iPad は自動ロックを「なし」に、画面の明るさの自動調整をオフにしておきます。通知はおやすみモードで止めておくと誤判定が減ります。

## 4. 調整

上から順にやります。

| 手順 | コマンド | 内容 |
|---|---|---|
| ① | `python tools/calibrate.py screen` | 映像の中の iPad の画面範囲を選ぶ |
| ② | `python tools/calibrate.py taptest` | 映像をクリックして、同じ場所がタップされるか確かめる（`hid.mode: "abs"`） |
| ②' | `python tools/calibrate.py rel` | ② でずれる・効かないときは `mode: "rel"` にして倍率を測り、もう一度 taptest |
| ③ | `python tools/grab_tool.py` | タップ座標の確認（クリック）と、テンプレートの切り出し（c キー） |
| ④ | `python tools/inspect_live.py` | アンカーのスコアとバニーの検出をその場で見て、閾値を決める |
| ⑤ | `python run.py --max-steps 4 --shots` | 1 周だけ動かし、到着時と向きを変えた後の画面を `logs/views/` に保存して確認 |
| ⑥ | `python run.py --show` | 本番。次の「放置して回す」を参照 |

### 放置して回す

```powershell
cd C:\AutoHuntingBunnyGirl\pc; python run.py --show
```

止めるまで周回を続けます。`--show` を付けなければウィンドウなしで動きます。
さいごのカギの世界か天空の世界のフィールドで起動してください。地名と景色から現在地を判定して、続きから回ります。
天空の世界でも場所が分からなければ、いったんさいごのカギの世界に戻ってから始めます。ほかの世界やダンジョンの中だと動かずに止まります。

一時停止と終了は、コンソールか `--show` のウィンドウを選んだ状態でキーを押します。

- `p`: 一時停止と再開。止めている間はボットは何も操作しないので、iPad を手で触っても大丈夫です。
- `q` か Ctrl+C: 終了

ファイルでも同じことができます。`pc\PAUSE` を置いている間は一時停止し、`pc\STOP` を置くと終了します。前回の残りは起動時に消します。

ほかに、実行中はこう動きます。

- Windows はスリープしないようにしてあります。画面が消えるのはかまいません。
- 通信切れなど想定外のエラーが出たら、10 秒待って現在地からやり直します。5 回続いたら止まります。
- 特定の地点から始めたいときは、`--start 1`（死者の城へ向かうところから）のように route の番号を指定します。

#### 証の記録と計測

戦闘後の「〇〇の証を手に入れた!」は、Windows の文字認識（`iruruka/ocr.ps1`）で読みます。日本語の OCR が入っていれば、ほかに入れるものはありません。
読んだ証の累計は `logs/items.json` に保存し、止めても続きから数えます。読んだメッセージの画像は `logs/items/` に残ります。
メッセージは 1 文字ずつ出るので、メッセージ欄の変化が止まってから読みます。読んだ文字はすべて `logs/bot.log` に `DEBUG メッセージ:` として残ります（画面には出ません）。「証」らしいのに読めなかったメッセージは警告を出し、`logs/items/*_unread.png` に画像を残します。数え漏れがあったら、まずここを見てください。

ヒャドガードの証（`items.highlight` で変えられます）を取ると、ターミナルに黄色の背景で次のように出ます。

```
★ ヒャドガードの証 を手に入れた！  所持 12/999（残り 987）  今回 1 個
```

所持数と目標は `pc\.env` に書きます。git には入れないファイルなので、最初は `pc\.env.example` をコピーして作ってください。
取るたびにボットが `HYADO_GUARD_OWNED` を 1 増やし、`HYADO_GUARD_GOAL`（999）に届いたら止まります。数を直したいときは、ボットを止めてから `.env` を書き換えます。

10 周ごと、ヒャドガードを取ったとき、終了時に、統計をログに出します。今回と累計の時間、周回数、戦闘数に加えて、次のようにペースと残り時間の見込みも出ます。

```
0.42個/時（戦闘 7.2 回に 1 個） → あと約 2300 時間（96 日）
```

累計は `logs/progress.json` に足していきます。一時停止していた時間は数えません。

### テンプレートの作り方

テンプレートは `pc/templates/` に置きます（git には入れません）。

- アンカー（`anchor_*.png`）: その画面でしか出ない UI です。`anchors` に `region` と一緒に書きます。
  - `field`: フィールド右下のルーラボタン。ルーラ一覧や会話中にも映っているので、ほかのアンカーが無いときだけフィールドとみなします。
  - `rula_list`: ルーラ一覧の見出し
  - `message`: 会話ウィンドウの角
  - `yesno`: 「いいえ」ボタン。「はい」は光るので向きません。
  - `battle_command`: 戦闘の「戦う」ボタン
  - `talk`: 近づくとスティックの中央に出る話しかけアイコン
- 地名（`area_*.png`）: ミニマップの下の地名です。`areas` に書き、現在地の判定に使います。
- 景色（`view_*.png`）: 到着した地点や、向きを変えた後の景色です。`views` に書き、ルートの `view`、`view_after`、`turn` で使います。
  ゲーム内の昼夜で色が変わるので、`view_kaze*.png` のように昼・夕方・夜の分を何枚か置いておくと、一番合うもので判定します。`"gray": true` にすると白黒で比べます。
- バニーガール（`bunny/shisha_*.png`、`bunny/kaze_*.png`）: 地点ごとに、実際の映像から向きやコマの違うものを数枚切り出します。
  探す範囲と縮尺は地点ごとに `searches` の `region` と `scale` で決めます。風の塔は遠くて小さく映るので `scale: 1.0` にしています。

### 閾値の決め方

バニーがいるときといないときのスコアを見て、その間に置きます。録画で確かめたときは、いるとき 0.77〜1.0、いないとき 0.53 以下だったので 0.7 にしました。

実行中の画面は次の場所に保存されます。見逃しがあれば、near_miss の画像からテンプレートを足してください。

- 閾値に少し届かなかった画面: `logs/near_miss/`
- 検出した画面: `logs/detections/`
- 景色が想定と違った画面: `logs/views/`

### ルートの書き方

```json
{ "name": "死者の城", "rula": ["this", 704],          // タブ（this=この世界で移動 / other=異世界に移動）と行の y
  "actions": [ { "turn": { "view": "shisha_left", "dx": 60, "hold": 0.06 } } ],
  "view_after": "shisha_left", "search": "shisha",
  "after_battle": "next" }                              // 戦ったあとも次の地点（風の塔）へ進む
{ "name": "さいごのカギの世界", "rula": ["other", 650], "home": true }   // 戦闘後に戻る地点
```

- ルーラ一覧の行は y=326 から 54 ずつ下にあります。行をタップすると、同じ行の右側（`rula_decide_x`）に「決定」が出ます。
- 戦闘のあとはバニーが去るまでタップが効かない時間があります。ルーラボタンは一覧が開くまで 1.2 秒ごとに押し直します（最大 6 秒、`ui.rula_retap` / `ui.rula_open_timeout`）。
- 天空の世界でルーラ一覧を開くと、最初から「この世界で移動」が選ばれています。さいごのカギの世界で開くと「異世界に移動」が選ばれています。そのため `this` の地点と、`"skip_tab": true` を付けた地点（さいごのカギから行くてんくうのカギの世界）ではタブを押さずに、そのまま行を押します。タブを押したい地点には `"skip_tab": false` を付けてください。
- `turn` はカメラボタンを中心から `dx` だけドラッグして少しずつ回し、景色が `view` と一致したところで止めます。
  このゲームはカメラ操作が反転しているので、左を向くには右（`dx > 0`）へドラッグします。
- `actions` には `tap`（`hold` で長押し）、`swipe`、`sleep`、`wait`（アンカー名を指定）も書けます。
- 戦ったあとは `home` の地点へ戻ります。`"after_battle": "next"` を書いた地点だけは、戦ったあとも次の地点へ進みます。

## 5. 動作の流れ

1. ルーラ: フィールドにいることを確かめてから、ルーラボタン、タブ、行、決定の順にタップします。
   前のフィールドが数秒残ったあと白くなり（field が消える）、新しいフィールドが `field_stable` 秒続いたら到着とみなします。
2. 景色を確かめます。違っていたら `logs/views/` に保存して警告を出します。そのあと `actions`（向きを変えるなど）を実行します。
3. `search` がある地点では数フレーム探し、4 フレーム中 2 フレーム以上で見つかったらいると判断します。
4. スティックを短く倒しては離して確かめる、を繰り返して近づきます。相手は直前のフレームから切り抜いた画像で追いかけます。
   風の塔のように途中に障害物がある地点では、`searches.<地点>.approach.via` で決めた寄り道の目印（バニーの位置からのずれ）へ先に向かいます。
   `via_until_dx` を書いておくと、バニーがプレイヤーからそのピクセル数だけ右に見えた時点で回り込めたとみなし、まっすぐバニーへ向かいます（風の塔は 40。バニーが階段の左端の近くにいると、0 では階段の角に乗り上げてしまうため）。
   一歩進んでも画面とバニーの位置がほとんど動かなかったら引っかかったとみなし、斜めによけてから進み直します。よける向きは `detour` の側（既定は左）から始めて、左右交互に試します。
   寄り道やよけるときのように横向きに歩くとカメラが回り込むので、その間は小刻み（`side_pulse` 秒）に歩きます。
   風の塔（`run: true`）では、まっすぐバニーへ向かう間はスティックを倒したまま走り、向きだけ直し続けます。近づいた・引っかかった・見失った・話しかけアイコンが出たら離して、小刻みな歩きに戻ります。
   追っているものの色（金髪の黄・服の赤）が見つけたときより大きく減ったら、階段や草にすり替わったとみなして探し直します。
   見失ったときは歩かずに止まり、3D 画面全体から探し直します。近づいて大きく見えているとテンプレート（遠くの姿）では見つからないので、最後に追っていた姿でも探します。`lost_pulses` 回続けて見つからなければあきらめます。
   話しかけアイコンが出たら、スティックの中央をタップします。
5. 「はい」「戦う」と進め、結果画面や会話はタップで送ります。戦闘が始まるまでは、途中でフィールドが一瞬見えても待ちます。
6. 戦闘をしたら `home`（さいごのカギの世界）へルーラして最初から。しなかったら次の地点へ進みます。
   死者の城だけは（`after_battle: "next"`）、戦ったあとも風の塔へ進みます。

フィールドに戻れないときは、会話、戦闘、ルーラ一覧を閉じてみます。3 回やってもだめなら止まります。
iPad の画面が消えている（自動ロックがかかった）ときは、何もタップせずにすぐ止まります。
ログは `logs/bot.log` に出ます。

## 6. うまくいかないとき

### ポインタの位置は合っているのにタップが効かない、長押し扱いになる、指でも操作できなくなる

iPadOS は絶対座標ポインタのボタンを離す信号を受け付けず、押しっぱなし扱いになります（ホーム画面なら長押しメニューから編集モードに入ってしまいます）。
そのため既定の `hid.click_via: "rel"` で、移動は絶対座標、クリックは相対マウスから送っています。`click_via` は `"abs"` にしないでください。
押しっぱなしになったら、Pi で `sudo systemctl restart iruruka-hid` を実行すると USB がつなぎ直されて解除されます。

### Ctrl+C で止めたツールのプロセスが残る

キャプボを閉じずに終わると、MiraBox のドライバの解放待ちで固まります。`capture.py` は終了時に必ず閉じるようにしてありますが、ウィンドウのあるツールは Esc か q で終わらせるのが確実です。

### abs モードでポインタが動かない、変な位置に行く

iPadOS が絶対座標デバイスを受け付けていないのかもしれません。`mode: "rel"` に切り替えて ②' をやってください。

### rel モードでずれる

`rel_step` を小さく（4 など）、`rel_interval` を大きく（0.01 など）すると、加速の影響が減ります。iPad の「設定 > アクセシビリティ > ポインタコントロール > 軌跡の速さ」は変えないでください。

### ポインタが映像に映らない

calibrate rel が使えないので、taptest でボタンが実際に押されるかを見ながら `rel_gain` を手で合わせてください。

### スティック操作でキャラが動かない

`ui.stick_center` と `stick_radius` をゲームのスティックの位置に合わせてください。

### バニーに近づけない（ログに `接近できなかった`）

ログに一歩ごとの画面の動きと、止まっているときの揺れ（静止）が出ています。そのときの画面は `logs/errors/` に `approach_timeout_*` として残ります。
障害物で止まっているなら、その地点の `searches.<地点>.approach` に `via`（寄り道の目印をバニーの位置から何ピクセルずらすか）を書くか、`detour` を `"right"` に変えてください。

### 向きが合わない（ログに `カメラ回転: ... に合わない`）

ログの「推移」に、回すたびの一致度が出ています。一番高いところでも閾値に届かないなら、その時間帯の景色を `view_*` に 1 枚足してください。

## 構成図について

`docs/hardware.png` と、ダークモード用の `docs/hardware-dark.png` は [stack-diagram](https://github.com/caru-ini/stack-diagram) で作りました。
元になっているのは `docs/diagram/hardware.src.html`（配置、線、文字）と `docs/diagram/icons/`（ロゴ。出どころは `manifest.json`）です。
直すときは src を書き換えて、次の 2 つで HTML と PNG を作り直します。Playwright と Chromium が必要です。

```powershell
cd C:\AutoHuntingBunnyGirl\docs\diagram; python $HOME\.claude\skills\stack-diagram\scripts\build.py hardware.src.html icons hardware.html --fonts $HOME\.claude\skills\stack-diagram\assets\fonts
```

```powershell
cd C:\AutoHuntingBunnyGirl\docs\diagram; python $HOME\.claude\skills\stack-diagram\scripts\render_png.py hardware.html ..\hardware.png --selector .canvas --scale 2
```

ロゴは各ブランドの商標です（アイコン: svgl / devicon / Lucide）。
