# main.py - UniKnect Gen1 Pro TTS 天气/签到播报盒上电自启入口

import time
from tts_box_app import TTSBoxApp


def main():
    # 上电预留 1.5s 缓冲，方便开发调试时按 Ctrl-C 进入 REPL
    time.sleep(1.5)
    app = TTSBoxApp()
    app.run()


if __name__ == "__main__":
    main()
