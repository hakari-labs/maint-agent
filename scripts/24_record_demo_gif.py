"""README に置くデモの GIF (docs/demo.gif・約 15 秒) を録る。

demo/ を手元で配信し、Playwright で頁を開いて決まった操作 (頭の数字を見せる → 再生の欄へ下がる →
問い A018 を押す → 回答と実行の記録を下へたどる) をして、1 コマずつ撮った画像を ffmpeg で GIF にする。
LLM も外の通信も使わない。頁 (demo/) は書き換えず、見せるための矢印は撮る時だけ頁に足す。

    pip install playwright        # ブラウザは手元の Google Chrome を使う (無ければ playwright install chromium)
    python3 -I scripts/24_record_demo_gif.py [--out docs/demo.gif] [--width 960] [--ffmpeg ffmpeg]

要るもの: playwright (Python)・ffmpeg。
"""

from __future__ import annotations

import argparse
import functools
import http.server
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
VIEW = {"width": 1280, "height": 800}
PICK = "A018"  # 1 回目の引用が照合に落ち、直しで戻った日本語の問い (回答・引用・ゲート・費用が 1 画面に揃う)
STEP = 0.1  # 矢印が動く間の 1 コマの秒数 (10 fps)
SCROLL_STEP = 0.15  # 下へ送る間の 1 コマの秒数 (送る間は画面全体が変わり、GIF が重くなるので粗くする)

CURSOR_JS = """
() => {
  const c = document.createElement("div");
  c.id = "rec-cursor";
  c.innerHTML = '<svg width="22" height="28" viewBox="0 0 22 28"><path d="M2 2 L2 22 L7.5 17 L11 25.5 L14.5 24 L11 15.5 L18.5 15.5 Z" fill="#111" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  Object.assign(c.style, {position: "fixed", left: "0px", top: "0px", zIndex: 99999, pointerEvents: "none",
                          transition: "none", display: "none"});
  const r = document.createElement("div");
  r.id = "rec-ring";
  Object.assign(r.style, {position: "fixed", width: "34px", height: "34px", marginLeft: "-17px", marginTop: "-17px",
                          borderRadius: "50%", border: "3px solid #c2410c", zIndex: 99998, pointerEvents: "none",
                          display: "none"});
  document.body.append(r, c);
}
"""


def ease(t: float) -> float:
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


class Recorder:
    def __init__(self, page: Any, outdir: Path) -> None:
        self.page = page
        self.outdir = outdir
        self.frames: list[tuple[Path, float]] = []

    def shot(self, seconds: float) -> None:
        path = self.outdir / f"f{len(self.frames):04d}.png"
        self.page.screenshot(path=str(path))
        self.frames.append((path, seconds))

    def scroll(self, to: float, seconds: float) -> None:
        start = float(self.page.evaluate("scrollY"))
        n = max(1, round(seconds / SCROLL_STEP))
        for i in range(1, n + 1):
            y = start + (to - start) * ease(i / n)
            self.page.evaluate("(y) => window.scrollTo({top: y, behavior: 'instant'})", y)
            self.shot(SCROLL_STEP)

    def cursor(self, x: float, y: float, ring: float = 0.0) -> None:
        self.page.evaluate(
            """([x, y, ring]) => {
              const c = document.getElementById("rec-cursor"), r = document.getElementById("rec-ring");
              c.style.display = "block"; c.style.left = (x - 2) + "px"; c.style.top = (y - 2) + "px";
              r.style.display = ring > 0 ? "block" : "none"; r.style.left = x + "px"; r.style.top = y + "px";
              r.style.transform = `scale(${0.6 + ring * 0.6})`; r.style.opacity = String(1 - ring * 0.7);
            }""",
            [x, y, ring],
        )

    def move(self, frm: tuple[float, float], to: tuple[float, float], seconds: float) -> None:
        n = max(1, round(seconds / STEP))
        for i in range(1, n + 1):
            t = ease(i / n)
            self.cursor(frm[0] + (to[0] - frm[0]) * t, frm[1] + (to[1] - frm[1]) * t)
            self.shot(STEP)


def serve(directory: Path) -> http.server.ThreadingHTTPServer:
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(directory)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def record(outdir: Path) -> list[tuple[Path, float]]:
    from playwright.sync_api import Error, sync_playwright

    server = serve(DEMO)
    url = f"http://127.0.0.1:{server.server_port}/?theme=light"
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome")
            except Error:
                browser = p.chromium.launch()
            page = browser.new_page(viewport=VIEW, color_scheme="light")
            page.goto(url)
            page.wait_for_selector(f"#pick-{PICK}", state="attached")
            page.evaluate("document.fonts.ready")
            page.evaluate(CURSOR_JS)
            page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            page.wait_for_timeout(300)
            rec = Recorder(page, outdir)

            rec.shot(2.8)  # 頭: 192 問の結果
            replay_top = float(page.evaluate("document.getElementById('replay').getBoundingClientRect().top + scrollY"))
            rec.scroll(replay_top - 8, 1.05)  # 30 問の再生へ
            rec.shot(0.8)

            box = page.locator(f"label:has(#pick-{PICK})").bounding_box()
            assert box is not None, f"{PICK} の行が画面に無い"
            target = (box["x"] + box["width"] * 0.45, box["y"] + box["height"] * 0.55)
            rec.cursor(700, 330)
            rec.shot(0.3)
            rec.move((700, 330), target, 0.8)
            page.mouse.click(*target)  # 本物の押下で選ぶ (頁の動きそのまま)
            page.wait_for_timeout(250)
            for ring in (0.0, 0.33, 0.66, 1.0):
                rec.cursor(*target, ring=ring)
                rec.shot(STEP)
            rec.cursor(*target)
            rec.shot(3.0)  # 回答の頭と実行の記録 (合計・やり直し・時間の流れ)

            page.evaluate("document.getElementById('rec-cursor').style.display = 'none'")
            rec.scroll(float(page.evaluate("scrollY")) + 760, 1.5)  # 引用と、ゲートの合否
            rec.shot(4.3)
            browser.close()
    finally:
        server.shutdown()
    return rec.frames


def to_gif(frames: list[tuple[Path, float]], out: Path, width: int, ffmpeg: str) -> None:
    listing = frames[0][0].parent / "frames.txt"
    lines = []
    for path, seconds in frames:
        lines += [f"file '{path.name}'", f"duration {seconds:.3f}"]
    lines.append(f"file '{frames[-1][0].name}'")  # concat は最後の 1 コマの長さを読まないので、もう一度置く
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    graph = (
        f"scale={width}:-1:flags=lanczos,split[a][b];"
        "[a]palettegen=max_colors=64:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle"
    )
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-filter_complex",
            graph,
            "-fps_mode",
            "vfr",
            "-loop",
            "0",
            str(out),
        ],  # 止まったコマは 1 枚のまま長く出す
        check=True,
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "demo.gif")
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    args = ap.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        frames = record(Path(tmp))
        to_gif(frames, args.out, args.width, args.ffmpeg)
    total = sum(s for _, s in frames)
    print(f"{args.out}  {len(frames)} コマ・{total:.1f} 秒・{args.out.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
