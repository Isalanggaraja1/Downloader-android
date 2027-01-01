"""Downloader MP4 / HLS sederhana untuk Windows (stream tanpa DRM/enkripsi)."""
import os, re, threading, time, shutil
import urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"

class Cancelled(Exception):
    pass

def fetch(url, referer="", start=0):
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    if start:
        headers["Range"] = f"bytes={start}-"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30)

def retry(job, stop):
    for attempt in range(5):
        try:
            return job()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise
            if attempt == 4:
                raise
        except OSError:
            if attempt == 4:
                raise
        if stop.wait(2 ** attempt):
            raise Cancelled()

def copy(response, out, stop, progress=None):
    done, total = 0, int(response.headers.get("Content-Length") or 0)
    while True:
        if stop.is_set():
            raise Cancelled()
        block = response.read(65536)
        if not block:
            break
        out.write(block)
        done += len(block)
        if progress and total:
            progress(done / total)
    if total and done < total:
        raise OSError("Unduhan terpotong")

def free_name(folder, stem, ext):
    path, n = os.path.join(folder, stem + ext), 1
    while os.path.exists(path):
        path, n = os.path.join(folder, f"{stem} ({n}){ext}"), n + 1
    return path

def download_file(url, referer, folder, stop, progress):
    stem = os.path.splitext(os.path.basename(urlsplit(url).path))[0]
    stem = re.sub(r"[^\w\- ]", "_", stem)[:80] or "video"
    part = os.path.join(folder, stem + ".part")
    def job():
        have = os.path.getsize(part) if os.path.exists(part) else 0
        with fetch(url, referer, have) as r:
            resumed = r.status == 206
            offset = have if resumed else 0
            size = offset + int(r.headers.get("Content-Length") or 0)
            with open(part, "ab" if resumed else "wb") as out:
                copy(r, out, stop, lambda f: progress((offset + f * (size - offset)) / size))
    retry(job, stop)
    result = free_name(folder, stem, ".mp4")
    os.replace(part, result)
    return result

def attrs(line):
    return {k: v.strip('"') for k, v in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.split(":", 1)[1])}

def playlist(url, referer):
    with fetch(url, referer) as r:
        lines = [x.strip() for x in r.read().decode("utf-8-sig").splitlines() if x.strip()]
        return lines, r.geturl()

def segments(url, referer):
    lines, base = playlist(url, referer)
    variants = [(int(attrs(a).get("BANDWIDTH", 0)), attrs(a).get("AUDIO"), urljoin(base, b))
                for a, b in zip(lines, lines[1:]) if a.startswith("#EXT-X-STREAM-INF:")]
    if variants:
        _, group, best = max(variants, key=lambda v: v[0])
        if any(x.startswith("#EXT-X-MEDIA:") and attrs(x).get("TYPE") == "AUDIO"
               and attrs(x).get("GROUP-ID") == group and "URI" in attrs(x) for x in lines):
            raise ValueError("Audio terpisah belum didukung")
        lines, base = playlist(best, referer)
    if any(x.startswith("#EXT-X-KEY") and "METHOD=NONE" not in x for x in lines):
        raise ValueError("Stream terenkripsi tidak didukung")
    if any(x.startswith("#EXT-X-BYTERANGE") for x in lines) or "#EXT-X-ENDLIST" not in lines:
        raise ValueError("Siaran langsung / BYTERANGE belum didukung")
    urls = []
    for x in lines:
        if x.startswith("#EXT-X-MAP:"):
            urls.append(urljoin(base, attrs(x)["URI"]))
        elif not x.startswith("#"):
            urls.append(urljoin(base, x))
    if not urls:
        raise ValueError("Playlist kosong")
    return urls

def download_hls(url, referer, folder, stop, progress):
    urls = segments(url, referer)
    ext = ".mp4" if urlsplit(urls[0]).path.endswith((".mp4", ".m4s")) else ".ts"
    temp = os.path.join(folder, f"_hls_{time.time_ns()}")
    os.makedirs(temp)
    failed = threading.Event()
    def one(item):
        i, u = item
        if stop.is_set() or failed.is_set():
            raise Cancelled()
        def job():
            with fetch(u, referer) as r, open(os.path.join(temp, str(i)), "wb") as out:
                copy(r, out, stop)
        try:
            retry(job, stop)
        except Exception:
            failed.set()
            raise
    try:
        with ThreadPoolExecutor(4) as pool:
            futures = [pool.submit(one, item) for item in enumerate(urls)]
            n = 0
            while n < len(futures):
                time.sleep(0.2)
                n = sum(f.done() for f in futures)
                progress(n / len(futures))
        errors = [f.exception() for f in futures if f.exception()]
        if errors:
            raise next((e for e in errors if not isinstance(e, Cancelled)), errors[0])
        result = free_name(folder, f"video_{int(time.time())}", ext)
        with open(result, "wb") as out:
            for i in range(len(urls)):
                with open(os.path.join(temp, str(i)), "rb") as f:
                    shutil.copyfileobj(f, out)
        return result
    finally:
        shutil.rmtree(temp, ignore_errors=True)

def download(url, referer, folder, stop, progress):
    kind = download_hls if urlsplit(url).path.lower().endswith(".m3u8") else download_file
    return kind(url, referer, folder, stop, progress)

def main():
    import tkinter as tk
    from tkinter import ttk, filedialog
    root = tk.Tk()
    root.title("Downloader")
    root.columnconfigure(0, weight=1)
    url, referer = tk.StringVar(), tk.StringVar()
    folder = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Downloads"))
    status, percent = tk.StringVar(value="Siap"), tk.DoubleVar()
    stop, state = threading.Event(), {"result": None}
    for label, var in (("Link MP4 / m3u8", url), ("Referer (opsional, alamat halaman)", referer), ("Simpan ke", folder)):
        ttk.Label(root, text=label).grid(sticky="w", padx=10)
        ttk.Entry(root, textvariable=var, width=70).grid(sticky="ew", padx=10, pady=(0, 6))
    ttk.Button(root, text="Pilih folder", command=lambda: folder.set(filedialog.askdirectory() or folder.get())).grid()
    ttk.Progressbar(root, variable=percent, maximum=1).grid(sticky="ew", padx=10, pady=8)
    ttk.Label(root, textvariable=status, wraplength=420).grid(padx=10)

    def work(*args):
        try:
            state["result"] = "Selesai: " + download(*args, stop, lambda f: state.update(value=f))
        except Cancelled:
            state["result"] = "Dibatalkan"
        except Exception as e:
            state["result"] = f"Gagal: {e}"

    def poll():
        percent.set(state.get("value", 0))
        if state["result"] is None:
            root.after(200, poll)
        else:
            status.set(state["result"])
            button.config(state="normal")

    def begin():
        stop.clear()
        state.update(result=None, value=0)
        status.set("Mengunduh...")
        button.config(state="disabled")
        threading.Thread(target=work, args=(url.get().strip(), referer.get().strip(), folder.get()), daemon=True).start()
        poll()

    button = ttk.Button(root, text="Unduh", command=begin)
    button.grid(pady=4)
    ttk.Button(root, text="Batal", command=stop.set).grid(pady=(0, 10))
    root.mainloop()

if __name__ == "__main__":
    main()
