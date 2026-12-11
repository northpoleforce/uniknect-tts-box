# deploy_tts_box.py - 基于 MicroPython Raw-Paste 流控协议一键部署 tts_box 固件至 STM32 /flash

import argparse
import base64
import glob
import os
import shutil
import struct
import subprocess
import sys
import time
import serial

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "micropython", "tts_box"))


def _read_exact(ser, n, timeout=10.0):
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while len(buf) < n and time.monotonic() < deadline:
        chunk = ser.read(n - len(buf))
        if chunk:
            buf += chunk
    if len(buf) < n:
        raise TimeoutError(f"Expected {n} bytes, got {len(buf)}: {bytes(buf)!r}")
    return bytes(buf)


def _read_until(ser, marker, timeout=15.0):
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while time.monotonic() < deadline:
        b = ser.read(1)
        if b:
            buf += b
            if buf.endswith(marker):
                return bytes(buf)
    raise TimeoutError(f"Timeout waiting for {marker!r}, got: {bytes(buf)!r}")


def _try_hardware_stlink_reset():
    st_info = shutil.which("st-info")
    if not st_info:
        return False
    try:
        res = subprocess.run([st_info, "--reset"], capture_output=True, text=True, timeout=6.0)
        if res.returncode == 0:
            print("[AUTO-RESET] 已通过 ST-LINK SWD (st-info --reset) 触发硬件复位")
            return True
    except Exception:
        pass
    return False


def _auto_break_reset_and_enter(ser, boot_wait_timeout=26.0):
    used_stlink = _try_hardware_stlink_reset()
    if not used_stlink:
        print("[AUTO-RESET] 串口当前被占用/阻塞，正在通过 UART Break 自动复位开发板（无需手动按 RESET）...")
        ser.reset_input_buffer()
        ser.send_break(duration=0.25)

    t0 = time.monotonic()
    deadline = t0 + boot_wait_timeout
    buf = bytearray()
    saw_c_init = False
    last_ctrl_c = 0.0

    while time.monotonic() < deadline:
        chunk = ser.read(512)
        if chunk:
            buf += chunk
            if not saw_c_init and (b"ql_module_hardware_init" in buf or b"Restart module done" in buf):
                saw_c_init = True
                print("[AUTO-RESET] 已检测到 STM32 重启，等待 EC200U 初始化完毕（约 10~12s）...")
            if (
                b"KeyboardInterrupt" in buf
                or b"\n>>>" in buf
                or b"\r>>>" in buf
                or b"[BOOT]" in buf
                or b"[SAFEBOOT]" in buf
                or b'Type "help()" for more information.' in buf
            ):
                time.sleep(0.25)
                ser.write(b"\x03\x03")
                time.sleep(0.25)
                ser.reset_input_buffer()
                ser.write(b"\x01")
                _read_until(ser, b"raw REPL; CTRL-B to exit\r\n>", timeout=3.0)
                print(f"[READY] 自动复位并进入 Raw REPL 成功（耗时 {time.monotonic() - t0:.1f}s）")
                return

        elapsed = time.monotonic() - t0
        if elapsed >= 5.0 and (time.monotonic() - last_ctrl_c) >= 0.45:
            last_ctrl_c = time.monotonic()
            ser.write(b"\x03\x03")
        time.sleep(0.05)

    raise TimeoutError("自动 UART Break 复位接管超时")


def enter_raw_repl(ser, wait_reset=False, wait_timeout=30.0, auto_reset=True):
    """进入 MicroPython Raw REPL；支持免按键 UART Break/ST-LINK 自动复位与等待手动按 RESET。"""
    def _try_once():
        ser.write(b"\r\x03\x03")
        time.sleep(0.35)
        ser.reset_input_buffer()
        ser.write(b"\x01")
        _read_until(ser, b"raw REPL; CTRL-B to exit\r\n>", timeout=2.5)

    try:
        _try_once()
        return
    except TimeoutError:
        pass

    if auto_reset:
        try:
            _auto_break_reset_and_enter(ser)
            return
        except Exception as e:
            print(f"[WARN] 自动复位未能进入 REPL: {e}")

    if not wait_reset:
        raise TimeoutError("无法进入 MicroPython Raw REPL")

    print("[WAIT] 串口暂未响应 REPL，请按一下 NUCLEO-F413ZH 底板上的黑色 RESET 按键（等待自动重连中）...")
    deadline = time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        try:
            _try_once()
            print("[OK] 已检测到开发板复位并成功进入 Raw REPL！")
            return
        except TimeoutError:
            time.sleep(0.4)
    raise TimeoutError(f"等待开发板复位超时 ({wait_timeout}s)，请检查 USB 线与 /dev/ttyACM0 权限。")


def exec_raw_paste(ser, code, timeout=20.0):
    """使用 MicroPython 官方 Raw-Paste 窗口确认协议执行代码（零丢包、自带流控）。"""
    data = code.encode("utf-8")
    ser.reset_input_buffer()
    ser.write(b"\x05A\x01")
    hdr = _read_exact(ser, 2, timeout=3.0)
    if hdr != b"R\x01":
        raise RuntimeError(f"Raw-paste not accepted: {hdr!r}")
    win_size = struct.unpack("<H", _read_exact(ser, 2, timeout=3.0))[0]
    # 遵循 MicroPython Raw-Paste 官方协议：设备紧随 window_size 后发送首个 \x01 授予第一窗口额度，因此初始 win_rem 必须为 0
    win_rem = 0

    idx = 0
    while idx < len(data):
        while win_rem == 0 or ser.in_waiting:
            ack = _read_exact(ser, 1, timeout=5.0)
            if ack == b"\x01":
                win_rem += win_size
            elif ack == b"\x04":
                ser.write(b"\x04")
                raise RuntimeError("Device aborted raw-paste transfer")
            else:
                raise RuntimeError(f"Unexpected raw-paste ack: {ack!r}")
        chunk = data[idx : idx + min(win_rem, 64)]
        ser.write(chunk)
        ser.flush()
        idx += len(chunk)
        win_rem -= len(chunk)

    ser.write(b"\x04")
    ser.flush()

    # 等待设备确认收到结束符 \x04
    while True:
        b = _read_exact(ser, 1, timeout=5.0)
        if b == b"\x04":
            break
        if b == b"\x01":
            continue
        raise RuntimeError(f"Unexpected byte before execution: {b!r}")

    # 读取 stdout\x04stderr\x04>
    stdout_raw = _read_until(ser, b"\x04", timeout=timeout)[:-1]
    stderr_raw = _read_until(ser, b"\x04>", timeout=timeout)[:-2]
    stdout = stdout_raw.decode("utf-8", errors="replace")
    stderr = stderr_raw.decode("utf-8", errors="replace")
    if stderr.strip():
        raise RuntimeError(f"Remote execution error:\n{stderr}\nStdout:\n{stdout}")
    return stdout


def upload_file(ser, local_path, remote_path):
    with open(local_path, "rb") as f:
        data = f.read()

    # 分批写入（每批 512B 原始字节），兼顾 STM32 堆内存与高速写入
    exec_raw_paste(ser, f"import binascii\n_f = open({remote_path!r}, 'wb')")
    batch_size = 512
    for i in range(0, len(data), batch_size):
        b64 = base64.b64encode(data[i : i + batch_size]).decode("ascii")
        exec_raw_paste(ser, f"_f.write(binascii.a2b_base64('{b64}'))")
    out = exec_raw_paste(ser, f"_f.close()\nimport os\ntry:\n os.sync()\nexcept Exception:\n pass\nprint(os.stat({remote_path!r})[6])")
    remote_len = int(out.strip().splitlines()[-1])
    if remote_len != len(data):
        raise RuntimeError(f"Size mismatch for {remote_path}: local={len(data)} remote={remote_len}")
    print(f"[UPLOAD OK] {os.path.basename(local_path):18s} -> {remote_path} ({remote_len} bytes)")


def main():
    parser = argparse.ArgumentParser(description="Deploy TTS Weather/Check-in Box firmware to STM32 /flash")
    parser.add_argument("--port", default="/dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--ca-cert", default="", help="Optional PEM root CA cert to upload as /flash/openmeteo_ca.pem")
    parser.add_argument("--wait-reset", action="store_true", help="If REPL does not respond, wait for user to press board RESET")
    parser.add_argument("--run-test", action="store_true", help="Run live boot + weather + TTS + MQTT self-test")
    parser.add_argument("--reboot", action="store_true", help="Soft reboot board after upload")
    parser.add_argument("--clean-flash", action="store_true", help="Clean non-tts_box files from /flash before upload")
    args = parser.parse_args()

    files = sorted(glob.glob(os.path.join(SRC_DIR, "*.py")))
    # main.py 放到最后上传，避免传输中途断电留下残缺入口
    files.sort(key=lambda p: (os.path.basename(p) == "main.py", os.path.basename(p)))
    if not files:
        print("No .py files found in", SRC_DIR)
        sys.exit(1)

    if not os.path.exists(args.port):
        print(f"[ERROR] 未找到串口设备 {args.port}，请确认 NUCLEO-F413ZH 的 CN1 Micro-USB 已连接。")
        sys.exit(2)

    try:
        ser = serial.Serial(args.port, args.baud, timeout=0.5)
    except serial.SerialException as e:
        print(f"[ERROR] 无法打开串口 {args.port}: {e}")
        print(f"[HINT]  如遇权限拒绝，可执行: sudo setfacl -m u:$USER:rw {args.port}")
        sys.exit(2)

    try:
        enter_raw_repl(ser, wait_reset=args.wait_reset)
        # 静音底层 C 侧 AT 日志，避免干扰 Raw-Paste 流控
        try:
            exec_raw_paste(ser, "from quectel import Log\nLog().set_level(Log.NONE)\n", timeout=5.0)
        except Exception:
            pass

        # 检查 /flash 剩余空间；若空间不足（例如残留其他演示项目脚本）则自动清理非 tts_box 文件
        keep_names = {os.path.basename(p) for p in files}
        if args.ca_cert:
            keep_names.add("openmeteo_ca.pem")
        need_bytes = sum(os.path.getsize(p) for p in files) + 24576
        free_out = exec_raw_paste(ser, "import os\nst = os.statvfs('/flash')\nprint(st[0]*st[3])", timeout=5.0)
        free_bytes = int(free_out.strip().splitlines()[-1])
        if args.clean_flash or free_bytes < need_bytes:
            print(f"[FLASH] 当前 /flash 剩余 {free_bytes}B（需要 ~{need_bytes}B），自动清理其他项目残留文件...")
            clean_code = (
                "import os\n"
                f"keep = {sorted(keep_names)!r}\n"
                "removed = []\n"
                "for n in os.listdir('/flash'):\n"
                "    if n not in keep:\n"
                "        try:\n"
                "            os.remove('/flash/' + n)\n"
                "            removed.append(n)\n"
                "        except Exception:\n"
                "            pass\n"
                "try:\n    os.sync()\nexcept Exception:\n    pass\n"
                "st = os.statvfs('/flash')\n"
                "print('REMOVED:', removed, 'FREE_NOW:', st[0]*st[3])\n"
            )
            print(" ", exec_raw_paste(ser, clean_code, timeout=8.0).strip())

        for fp in files:
            name = os.path.basename(fp)
            upload_file(ser, fp, f"/flash/{name}")

        if args.ca_cert and os.path.isfile(args.ca_cert):
            upload_file(ser, args.ca_cert, "/flash/openmeteo_ca.pem")

        if args.run_test:
            print("[TEST] Soft resetting to reload modules and running live self-test...")
            ser.write(b"\x02")
            time.sleep(0.1)
            ser.write(b"\x04")
            time.sleep(0.8)
            enter_raw_repl(ser)
            test_code = """
import gc
from tts_box_app import TTSBoxApp
app = TTSBoxApp()
app.boot()
app.audio.wait_until_idle(25000)
print('STATE_ONLINE:', app.net_online, 'MQTT:', app.mqtt_online, 'MEDIA:', app.storage.media_name)
print('INDOOR:', app.sensors.last_temp, app.sensors.last_humi, 'LUX_V:', app.sensors.last_lux_v, 'DARK:', app.sensors.light.is_dark)
print('WEATHER:', app.weather)
print('SPEECH:', app.last_speech)
print('MEM_FREE:', gc.mem_free())
app.deinit()
"""
            out = exec_raw_paste(ser, test_code, timeout=45.0)
            print(out)

        if args.reboot:
            ser.write(b"\x02")
            time.sleep(0.1)
            ser.write(b"\x04")
            print("[REBOOT] Soft reboot triggered (Ctrl-D), main.py auto-starting")
        else:
            ser.write(b"\x02")
    finally:
        ser.close()


if __name__ == "__main__":
    main()
