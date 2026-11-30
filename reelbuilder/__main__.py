"""Launch Reel Builder: local server + native window (pywebview) or browser fallback."""
import os
import sys
import threading
import webbrowser

from .server import serve


def main():
    srv = serve(int(os.environ.get("REELBUILDER_PORT", 0)))
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        from . import brain
        brain.background_check()
    except Exception:
        pass
    if "--browser" not in sys.argv:
        try:
            import webview
            webview.create_window("Reel Builder", url, width=1380, height=900, min_size=(1100, 700),
                                  background_color="#0b0b0c")
            webview.start()
            return
        except Exception as e:
            print("Native window unavailable, opening browser:", e)
    webbrowser.open(url)
    print("Reel Builder running at", url)
    threading.Event().wait()


if __name__ == "__main__":
    main()
