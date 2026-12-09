#!/bin/bash
# Raspberry Pi 4B を iPad 用の USB HID マウスにする（USB Gadget / configfs）
#
# 使い方: sudo ./setup_gadget.sh [both|rel|abs]
#   both : 相対マウス(/dev/hidg0) + 絶対座標ポインタ(/dev/hidg1)   ← 既定
#   rel  : 相対マウスのみ(/dev/hidg0)
#   abs  : 絶対座標ポインタのみ(/dev/hidg0)
#
# 事前に /boot/firmware/config.txt に「dtoverlay=dwc2,dr_mode=peripheral」を追記して再起動しておくこと。
set -euo pipefail

MODE="${1:-both}"
G=/sys/kernel/config/usb_gadget/iruruka_hid

modprobe libcomposite

# 既存ガジェットの片付け
if [ -d "$G" ]; then
  echo "" > "$G/UDC" 2>/dev/null || true
  for f in "$G"/configs/c.1/*; do [ -L "$f" ] && rm -f "$f"; done
  rmdir "$G/configs/c.1/strings/0x409" 2>/dev/null || true
  rmdir "$G/configs/c.1" 2>/dev/null || true
  for d in "$G"/functions/*; do [ -d "$d" ] && rmdir "$d"; done
  rmdir "$G/strings/0x409" 2>/dev/null || true
  rmdir "$G"
fi

mkdir -p "$G"
cd "$G"
echo 0x1d6b > idVendor     # Linux Foundation
echo 0x0104 > idProduct    # Multifunction Composite Gadget
echo 0x0100 > bcdDevice
echo 0x0200 > bcdUSB

mkdir -p strings/0x409
echo "iruruka0001"      > strings/0x409/serialnumber
echo "RaspberryPi"      > strings/0x409/manufacturer
echo "Pi HID Pointer"   > strings/0x409/product

mkdir -p configs/c.1/strings/0x409
echo "HID" > configs/c.1/strings/0x409/configuration
echo 100   > configs/c.1/MaxPower

# 相対マウス: [buttons(1), dx(int8), dy(int8), wheel(int8)]
make_rel() {
  local F=functions/hid.$1
  mkdir -p "$F"
  echo 2 > "$F/protocol"     # mouse
  echo 1 > "$F/subclass"     # boot interface
  echo 4 > "$F/report_length"
  printf '\x05\x01\x09\x02\xa1\x01\x09\x01\xa1\x00\x05\x09\x19\x01\x29\x03\x15\x00\x25\x01\x95\x03\x75\x01\x81\x02\x95\x01\x75\x05\x81\x03\x05\x01\x09\x30\x09\x31\x09\x38\x15\x81\x25\x7f\x75\x08\x95\x03\x81\x06\xc0\xc0' > "$F/report_desc"
  ln -s "$F" configs/c.1/
}

# 絶対座標ポインタ: [buttons(1), x(uint16 LE 0..32767), y(uint16 LE 0..32767)]
make_abs() {
  local F=functions/hid.$1
  mkdir -p "$F"
  echo 0 > "$F/protocol"
  echo 0 > "$F/subclass"
  echo 5 > "$F/report_length"
  printf '\x05\x01\x09\x02\xa1\x01\x09\x01\xa1\x00\x05\x09\x19\x01\x29\x03\x15\x00\x25\x01\x95\x03\x75\x01\x81\x02\x95\x01\x75\x05\x81\x03\x05\x01\x09\x30\x09\x31\x16\x00\x00\x26\xff\x7f\x75\x10\x95\x02\x81\x02\xc0\xc0' > "$F/report_desc"
  ln -s "$F" configs/c.1/
}

case "$MODE" in
  both) make_rel usb0; make_abs usb1 ;;
  rel)  make_rel usb0 ;;
  abs)  make_abs usb0 ;;
  *) echo "MODE は both / rel / abs のいずれか"; exit 1 ;;
esac

UDC_NAME=$(ls /sys/class/udc | head -n1)
if [ -z "$UDC_NAME" ]; then
  echo "UDC が見つかりません。config.txt の dtoverlay=dwc2,dr_mode=peripheral と再起動を確認してください。"
  exit 1
fi
echo "$UDC_NAME" > UDC

sleep 0.5
chmod 666 /dev/hidg* || true
echo "OK: mode=$MODE, devices: $(ls /dev/hidg* | tr '\n' ' ')"
