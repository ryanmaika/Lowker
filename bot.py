import json
import os
import random
import re
import time
from io import BytesIO
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
from PIL import Image
from google import genai

# ===== KONFIGURASI ENV (GitHub Secrets) =====
SERPER_API_KEY = os.environ["SERPER_API_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]

# Zernio API untuk Threads
ZERNIO_API_KEY = os.environ.get("ZERNIO_API_KEY")
ZERNIO_THREADS_ACCOUNT_ID = os.environ.get("ZERNIO_THREADS_ACCOUNT_ID")

POSTED_FILE = "posted.json"
MIN_IMAGE_WIDTH = 400
MIN_IMAGE_HEIGHT = 400

JATIM_QUERY = (
    '("lowongan kerja" OR "loker" OR "hiring") '
    '("Jawa Timur" OR "Surabaya" OR "Sidoarjo" OR "Malang" OR "Gresik" '
    'OR "Kediri" OR "Mojokerto" OR "Jember" OR "Banyuwangi" OR "Pasuruan" '
    'OR "Madiun" OR "Blitar" OR "Probolinggo" OR "Tuban" OR "Lamongan" OR "Bojonegoro")'
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}

client = genai.Client(api_key=GEMINI_API_KEY)


def load_posted():
    """
    Format posted.json:
    {
      "urls": [...],
      "jobs": ["pt sinar maju|admin gudang|sidoarjo", ...]
    }
    Tetap kompatibel jika file lama masih berbentuk list [].
    """
    if not os.path.exists(POSTED_FILE):
        return {"urls": [], "jobs": []}
    with open(POSTED_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return {"urls": data, "jobs": []}
    return {
        "urls": data.get("urls", []),
        "jobs": data.get("jobs", []),
    }


def save_posted(data):
    clean = {
        "urls": data["urls"][-500:],
        "jobs": data["jobs"][-500:],
    }
    with open(POSTED_FILE, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)


def make_job_key(job):
    """Membuat kunci unik dari perusahaan + posisi + kota agar lowongan sama beda web tetap di-skip."""
    def norm(text):
        return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()

    return f"{norm(job.get('perusahaan', ''))}|{norm(job.get('posisi', ''))}|{norm(job.get('kota', ''))}"


def search_google_jobs():
    url = "https://google.serper.dev/search"
    headers = {"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"}
    payload = {
        "q": JATIM_QUERY,
        "gl": "id",
        "hl": "id",
        "tbs": "qdr:d",  # Standar Serper: 24 jam terakhir (ganti "qdr:w" jika ingin 1 minggu)
        "num": 10,
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=30)
    if not resp.ok:
        print(f"[Serper Error {resp.status_code}]: {resp.text}")
        resp.raise_for_status()
    return resp.json().get("organic", [])


def fetch_page_data(page_url, poster_output="poster.jpg"):
    """
    Mengambil teks halaman (untuk ekstrak email & detail) sekaligus mencoba mengunduh
    poster asli jika tersedia di halaman tersebut.
    Mengembalikan tuple: (page_text, found_emails, poster_path_or_None)
    """
    try:
        r = requests.get(page_url, headers=HEADERS, timeout=20)
        r.raise_for_status()
    except Exception as e:
        print(f"[Info] Tidak bisa membuka halaman {page_url}: {e}")
        return "", [], None

    soup = BeautifulSoup(r.text, "html.parser")

    # Ekstrak teks & semua alamat email yang tertera di halaman
    page_text = soup.get_text(separator=" ", strip=True)[:6000]
    found_emails = list(
        dict.fromkeys(
            re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", r.text)
        )
    )
    found_emails = [
        em for em in found_emails
        if not any(bad in em.lower() for bad in ["example.com", "sentry", "wixpress", ".png", ".jpg"])
    ]

    # Cari kandidat poster asli
    candidates = []
    for meta_attr in [
        {"property": "og:image"},
        {"name": "twitter:image"},
        {"property": "og:image:url"},
    ]:
        tag = soup.find("meta", attrs=meta_attr)
        if tag and tag.get("content"):
            candidates.append(urljoin(page_url, tag["content"].strip()))

    container = soup.find("article") or soup.find("main") or soup
    for img in container.find_all("img"):
        src = img.get("data-src") or img.get("data-lazy-src") or img.get("src")
        if not src:
            continue
        full_url = urljoin(page_url, src.strip())
        low = full_url.lower()
        if any(bad in low for bad in ["logo", "icon", "avatar", "favicon", ".svg", "banner-iklan"]):
            continue
        if full_url not in candidates:
            candidates.append(full_url)

    poster_path = None
    for img_url in candidates[:10]:
        try:
            ir = requests.get(img_url, headers=HEADERS, timeout=15)
            ir.raise_for_status()
            if "image" not in ir.headers.get("Content-Type", "").lower():
                continue

            img = Image.open(BytesIO(ir.content))
            w, h = img.size
            if w < MIN_IMAGE_WIDTH or h < MIN_IMAGE_HEIGHT:
                continue

            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            img.save(poster_output, format="JPEG", quality=92)
            poster_path = poster_output
            print(f"[Poster Asli] Ditemukan ({w}x{h}) dari: {img_url}")
            break
        except Exception:
            continue

    if not poster_path:
        print(f"[Info] Tidak ada poster asli di {page_url}, lanjut mode teks + email.")

    return page_text, found_emails, poster_path


def extract_and_filter_with_ai(title, snippet, link, page_text, found_emails):
    prompt = f"""
Anda adalah AI kurator lowongan kerja untuk @bursakerjajawatimur.
Analisis informasi lowongan kerja berikut:
Judul: {title}
Cuplikan: {snippet}
Link: {link}
Teks Halaman (potongan): {page_text[:3000]}
Email yang terdeteksi di halaman: {", ".join(found_emails) if found_emails else "Tidak ditemukan"}

Tugas:
1. Tentukan apakah ini benar-benar lowongan kerja aktif yang penempatannya HANYA di Provinsi Jawa Timur.
   Jika lokasinya di luar Jawa Timur, atau hanya berita/artikel umum, atau tidak jelas, kembalikan JSON dengan "is_valid_jatim": false.
2. Jika valid, ekstrak informasi ke dalam format JSON murni tanpa markdown:
{{
  "is_valid_jatim": true,
  "posisi": "Nama Posisi",
  "kota": "Kota/Kabupaten di Jawa Timur",
  "perusahaan": "Nama Perusahaan (jika tidak tercantum, tulis: Lihat pada sumber/poster)",
  "email_lamaran": "Alamat email pengiriman lamaran kerja yang paling tepat (jika tidak ada email sama sekali, tulis: Tidak tertera di sumber)"
}}
"""
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
    )
    raw = response.text.strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        return data if data.get("is_valid_jatim") else None
    except json.JSONDecodeError:
        return None


def build_fb_caption(job, has_poster):
    if has_poster:
        cara_melamar = "Kualifikasi & Cara Melamar: Ikuti Petunjuk Pada Poster"
    else:
        email = job.get("email_lamaran", "Tidak tertera di sumber")
        cara_melamar = f"Alamat email pengiriman lamaran kerja : {email}"

    return (
        f"LOWONGAN KERJA : {job['posisi']}\n"
        f"PENEMPATAN : {job['kota']}\n"
        f"PERUSAHAAN: {job['perusahaan']}\n\n"
        f"{cara_melamar}\n"
        f"👍Mohon bantu sebarkan informasi ini kepada teman, kerabat, atau sahabat yang sedang membutuhkan pekerjaan. Semoga bermanfaat!\n"
        f"📌 DISCLAIMER: \n"
        f"@bursakerjajawatimur tidak bertanggung jawab atas segala kerugian dalam proses rekrutmen. "
        f"Harap tetap berhati-hati, perusahaan resmi tidak pernah meminta imbalan uang dalam bentuk apa pun."
    )


def build_threads_caption(job, has_poster):
    """Versi ringkas khusus Threads agar selalu di bawah 500 karakter dan tidak terpotong."""
    if has_poster:
        cara = "Kualifikasi & Cara Melamar: Cek Poster"
    else:
        email = job.get("email_lamaran", "Tidak tertera di sumber")
        cara = f"Email lamaran: {email}"

    text = (
        f"LOWONGAN KERJA : {job['posisi']}\n"
        f"PENEMPATAN : {job['kota']}\n"
        f"PERUSAHAAN: {job['perusahaan']}\n\n"
        f"{cara}\n\n"
        f"📌 Disclaimer: @bursakerjajawatimur tidak bertanggung jawab atas segala kerugian rekrutmen. "
        f"Perusahaan resmi tidak pernah meminta biaya."
    )
    return text[:500]


def post_to_facebook_page(caption, image_path=None):
    if image_path:
        url = f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/photos"
        with open(image_path, "rb") as img:
            r = requests.post(
                url,
                data={"caption": caption, "access_token": FB_PAGE_TOKEN},
                files={"source": img},
                timeout=60,
            )
        r.raise_for_status()
        photo_id = r.json().get("id")
        print(f"[FB] Berhasil post FOTO photo_id: {photo_id}")
        return photo_id
    else:
        url = f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/feed"
        r = requests.post(
            url,
            data={"message": caption, "access_token": FB_PAGE_TOKEN},
            timeout=60,
        )
        r.raise_for_status()
        post_id = r.json().get("id")
        print(f"[FB] Berhasil post TEKS post_id: {post_id}")
        return None


def get_fb_photo_url(photo_id):
    if not photo_id:
        return None
    url = f"https://graph.facebook.com/v21.0/{photo_id}"
    params = {"fields": "images", "access_token": FB_PAGE_TOKEN}
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    images = r.json().get("images", [])
    return images[0]["source"] if images else None


def post_to_threads(caption, image_url=None):
    if not (ZERNIO_API_KEY and ZERNIO_THREADS_ACCOUNT_ID):
        print("[Threads/Zernio] Dilewati (API key / account ID belum diisi).")
        return

    url = "https://zernio.com/api/v1/posts"
    headers = {
        "Authorization": f"Bearer {ZERNIO_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "content": caption[:500],
        "platforms": [
            {
                "platform": "threads",
                "accountId": ZERNIO_THREADS_ACCOUNT_ID,
            }
        ],
        "publishNow": True,
    }
    if image_url:
        payload["mediaItems"] = [{"type": "image", "url": image_url}]

    r = requests.post(url, headers=headers, json=payload, timeout=30)
    if not r.ok:
        print(f"[Zernio Error {r.status_code}]: {r.text}")
        r.raise_for_status()
    data = r.json()
    mode = "FOTO" if image_url else "TEKS"
    print(f"[Threads/Zernio] Berhasil post ({mode}): {data.get('post', {}).get('_id')}")


def main():
    posted = load_posted()
    results = search_google_jobs()
    count = 0

    for idx, item in enumerate(results):
        link = item.get("link", "")
        # Lapis 1: Cek URL
        if not link or link in posted["urls"]:
            continue

        try:
            page_text, found_emails, poster_path = fetch_page_data(link)

            job = extract_and_filter_with_ai(
                item.get("title", ""),
                item.get("snippet", ""),
                link,
                page_text,
                found_emails,
            )
            if not job:
                posted["urls"].append(link)
                continue

            # Lapis 2: Cek duplikat isi (perusahaan + posisi + kota)
            job_key = make_job_key(job)
            if job_key in posted["jobs"]:
                print(f"[Skip Duplikat] Lowongan sudah pernah diposting: {job_key}")
                posted["urls"].append(link)
                continue

            # Opsi 2: Jeda acak 2-4 menit sebelum posting berikutnya (jika sudah ada posting sebelumnya di sesi ini)
            if count > 0:
                jeda = random.randint(120, 240)
                print(f"[Jeda] Menunggu {jeda} detik sebelum posting berikutnya...")
                time.sleep(jeda)

            has_poster = poster_path is not None
            fb_caption = build_fb_caption(job, has_poster)
            threads_caption = build_threads_caption(job, has_poster)

            photo_id = post_to_facebook_page(fb_caption, image_path=poster_path)
            fb_img_url = get_fb_photo_url(photo_id)
            post_to_threads(threads_caption, image_url=fb_img_url)

            posted["urls"].append(link)
            posted["jobs"].append(job_key)
            count += 1

        except Exception as e:
            print(f"[Error] Gagal memproses {link}: {e}")
            continue

    save_posted(posted)
    print(f"Selesai. Total posting baru: {count}")


if __name__ == "__main__":
    main()
