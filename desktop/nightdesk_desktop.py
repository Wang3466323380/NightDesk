import base64
import os
import sys
from pathlib import Path
import webview

DEFAULT_URL = "http://43.142.30.211:8080"


class DesktopBridge:
    def save_png(self, filename: str, data_url: str) -> str:
        try:
            if not data_url or not data_url.startswith("data:image/png;base64,") or len(data_url) > 3_000_000:
                return "ERR:invalid_png"
            b64 = data_url[len("data:image/png;base64,") :]
            raw = base64.b64decode(b64)
            if len(raw) < 24 or len(raw) > 2_000_000 or raw[:8] != b"\x89PNG\r\n\x1a\n":
                return "ERR:invalid_png_signature"
            pictures = Path.home() / "Pictures" / "NightDesk"
            pictures.mkdir(parents=True, exist_ok=True)
            safe_name = os.path.basename(filename or "nightdesk-pixel.png")
            if not safe_name.endswith(".png"):
                safe_name += ".png"
            out_path = pictures / safe_name
            out_path.write_bytes(raw)
            return str(out_path)
        except Exception as exc:
            return f"ERR:{exc}"


def main() -> None:
    storage_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "NightDesk" / "WebView2"
    storage_dir.mkdir(parents=True, exist_ok=True)

    url = os.environ.get("NIGHTDESK_URL", DEFAULT_URL)
    bridge = DesktopBridge()

    webview.create_window(
        title="🌙 夜航自习室 · NightDesk",
        url=url,
        width=1280,
        height=840,
        min_size=(920, 620),
        background_color="#070B17",
        js_api=bridge,
    )
    webview.start(
        gui="edgechromium",
        private_mode=False,
        storage_path=str(storage_dir),
    )


if __name__ == "__main__":
    main()
