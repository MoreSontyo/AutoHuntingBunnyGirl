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
| ⑤ | `python run.py --dry-run --show` | 操作せずに状態遷移の判定だけ確認 |
| ⑥ | `python run.py --show` | 本番。止めるときは q キー / Ctrl+C / `pc/STOP` ファイルを作る |

### ③ テンプレートの作り方
- **アンカー**（`templates/anchor_*.png`）: その画面でしか出ない固定 UI。
  - `field`: フィールドで常に出ているボタン等
  - `menu`: メニューを開いたときの枠
  - `rula_list`: ルーラの行き先一覧
  - `battle_command`: 戦闘コマンド選択
  切り出したときに表示される `region` を config に貼ります。
- **バニーガール**（`templates/bunny_01.png`, `bunny_02.png` …）: 実映像から、歩きアニメの各コマ・向き違いを数枚～十数枚。
  `f` キーで一時停止すると切り出しやすいです。
  背景をペイントソフトで透明にした PNG にすると、背景を無視して照合するので精度が上がります。
- `search.region` は UI ボタンを含まないフィールド部分だけにする（誤検出防止）。

### ④ 閾値の決め方
- バニーがいるときのスコアと、いない（別モンスターだけの）ときのスコアを見て、その間に置きます。
- 実行中、閾値に少し届かなかった画面は `logs/near_miss/`、検出した画面は `logs/detections/` に保存されます。
  誤検出・見逃しがあればここを見てテンプレートや閾値を直してください。
- それでも別モンスターと混同する場合は `search.color_check`（HSV 範囲と最低割合）を有効にします。

### ルーラ手順の書き方（`rula_sequence`）
```json
{ "tap": [x, y], "wait": "menu", "timeout": 5 }   // タップして目印が出るまで待つ
{ "tap": [x, y], "sleep": 0.6 }                    // タップして一定時間待つ
{ "wait": "field", "timeout": 25, "settle": 1.5 }  // 到着待ち＋落ち着くまで待つ
```
できるだけ `sleep` ではなく `wait` を使うと、読み込みが遅いときも崩れません。

## 5. 動作の流れと安全装置

1. フィールドにいるか確認（いなければ `recovery.actions` → だめなら最大3回で **安全停止**）
2. ルーラ（各ステップで目印待ち、タイムアウトしたら画面を保存して復帰）
3. 数秒間探索 → 連続数フレームで見つかったら確定（単発の誤検出は無視）
4. 主人公 → バニーの方向へスティックを押しっぱなしで毎フレーム追跡
   - 途中で画面が変わったらスティックを離して戦闘画面を待つ
   - 見失ったら次のルーラへ
5. 戦闘: `battle_command` が出たら `command_actions`、それ以外はメッセージ送り
   - `enemy_check` を有効にすると、相手がバニー以外のときは `flee_actions` で逃げる
6. フィールドに戻ったら 2 へ

ログは `logs/bot.log` に出ます（20回ごとに統計も出力）。

## 6. よくあるつまずき

- **ポインタは合うのにタップが効かない／長押し扱いになる／ゲームが指でも触れなくなる**:
  iPadOS は**絶対座標ポインタのボタン解放を受け付けません**（押しっぱなし扱いになり、ホーム画面なら長押しメニュー→編集モードになる）。
  そのため `hid.click_via: "rel"`（既定）で、**移動は絶対座標・クリックは相対マウス**から送っています。`click_via` を `"abs"` にしないでください。
  押しっぱなしになってしまったら、Pi で `sudo systemctl restart iruruka-hid`（USB 再接続）で解除できます。
- **Ctrl+C で止めたツールのプロセスが残る**: キャプボを閉じずに終わると MiraBox のドライバ解放待ちで固まります。`capture.py` は終了時に必ず閉じるようにしてあります。ウィンドウ系ツールは Esc / q で終了するのが確実です。
- **abs モードでポインタが動かない／変な位置に行く**: iPadOS が絶対座標デバイスを受け付けていない可能性があります。`mode: "rel"` に切り替えて ②' の手順を行ってください。
- **rel モードでずれる**: `rel_step` を小さく（4 など）、`rel_interval` を大きく（0.01 など）すると加速の影響が減ります。iPad の「設定 > アクセシビリティ > ポインタコントロール > 軌跡の速さ」も固定のまま変えないでください。
- **ポインタが映像に映らない**: calibrate rel ができないので、taptest で実際にボタンが押されるかを見ながら `rel_gain` を手で調整してください。
- **スティック操作で動かない**: `approach.stick_center` / `stick_radius` を実際のゲームの操作に合わせてください（タッチ位置からドラッグで移動する方式なら、center を画面下の空いている場所に）。
