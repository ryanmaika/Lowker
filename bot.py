import json
import os
import re
from datetime import datetime
from io import BytesIO
import requests
from PIL import Image, ImageDraw, ImageFont
from google import genai

# ===== KONFIGURASI ENV (GitHub Secrets) =====
SERPER_API_KEY = os.environ["SERPER_API_KEY"]          # Daftar gratis di serper.dev
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]          # Dari Google AI Studio
FB_PAGE_ID = os.environ["FB_PAGE_ID"]                  # ID Facebook Page
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]            # Page Access Token (Never Expire)
THREADS_USER_ID = os.environ.get("THREADS_USER_ID")    # Opsional (isi jika Threads sudah aktif)
THREADS_ACCESS_TOKEN = os.environ.get("THREADS_ACCESS_TOKEN")

POSTED_FILE = "posted.json"
MAX_POST_PER_RUN = 3

JATIM_QUERY = (
    '("lowongan kerja" OR "loker" OR "hiring") '
    '("Jawa Timur" OR "Surabaya" OR "Sidoarjo" OR "Malang" OR "Gresik" '
    'OR "Kediri" OR "Mojokerto" OR "Jember" OR "Banyuwangi" OR "Pasuruan" '
    'OR "Madiun" OR "Blitar" OR "Probolinggo" OR "Tuban" OR "Lamongan" OR "Bojonegoro")'
)

client = genai.Client(api_key=GEMINI_API_KEY)


def load_posted():
    if not os.path.exists(POSTED_FILE):
        return []
    with open(POSTED_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_posted(data):
    with open(POSTED_FILE, "w", encoding="utf-8") as f:
        json.dump(data[-300:], f, indent=2)  # Simpan 300 URL terakhir


def search_google_jobs():
    url = "https://google.serper.dev/search"
    headers = {"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"}
    payload = {
        "q": JATIM_QUERY,
        "gl": "id",
        "hl": "id",
        "tbs": "qdr:d2",  # Filter 2x24 jam terakhir yang terindeks Google
        "num": 10,
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json().get("organic", [])


def extract_and_filter_with_ai(title, snippet, link):
    prompt = f"""
Anda adalah AI kurator lowongan kerja untuk @bursakerjajawatimur.
Analisis hasil pencarian Google berikut:
Judul: {title}
Cuplikan: {snippet}
Link: {link}

Tugas:
1. Tentukan apakah ini benar-benar lowongan kerja aktif yang penempatannya HANYA di Provinsi Jawa Timur.
   Jika lokasinya di luar Jawa Timur, atau hanya berita/artikel umum, atau tidak jelas, kembalikan JSON dengan "is_valid_jatim": false.
2. Jika valid, ekstrak informasi ke dalam format JSON murni tanpa markdown:
{{
  "is_valid_jatim": true,
  "posisi": "Nama Posisi",
  "kota": "Kota/Kabupaten di Jawa Timur",
  "perusahaan": "Nama Perusahaan (jika tidak tercantum, tulis: Perusahaan Tertera di Link)",
  "kualifikasi_singkat": ["poin 1", "poin 2", "poin 3"],
  "cara_melamar": "Instruksi singkat melamar atau cek link sumber"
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


def build_caption(job):
    return (
        f"LOWONGAN KERJA : {job['posisi']}\n"
        f"PENEMPATAN : {job['kota']}\n"
        f"PERUSAHAAN: {job['perusahaan']}\n\n"
        f"Kualifikasi & Cara Melamar: Ikuti Petunjuk Pada Poster\n"
        f"👍Mohon bantu sebarkan informasi ini kepada teman, kerabat, atau sahabat yang sedang membutuhkan pekerjaan. Semoga bermanfaat!\n"
        f"📌 DISCLAIMER: \n"
        f"@bursakerjajawatimur tidak bertanggung jawab atas segala kerugian dalam proses rekrutmen. "
        f"Harap tetap berhati-hati, perusahaan resmi tidak pernah meminta imbalan uang dalam bentuk apa pun."
    )


def generate_poster(job, source_url, output_path="poster.png"):
    w, h = 1080, 1080
    img = Image.new("RGB", (w, h), "#0F172A")
    draw = ImageDraw.Draw(img)

    # Fallback font bawaan Linux Ubuntu (GitHub Actions)
    def get_font(size, bold=False):
        paths = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        for p in paths:
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
        return ImageFont.load_default()

    f_badge = get_font(30, bold=True)
    f_title = get_font(56, bold=True)
    f_sub = get_font(36, bold=False)
    f_body = get_font(30, bold=False)
    f_small = get_font(24, bold=False)

    # Header accent
    draw.rectangle([0, 0, w, 130], fill="#2563EB")
    draw.text((60, 45), "LOWONGAN KERJA JAWA TIMUR • @bursakerjajawatimur", fill="#FFFFFF", font=f_badge)

    # Konten utama
    y = 200
    draw.text((60, y), "POSISI YANG DICARI:", fill="#94A3B8", font=f_small)
    y += 40
    draw.text((60, y), job["posisi"][:42], fill="#F8FAFC", font=f_title)

    y += 110
    draw.text((60, y), f"Perusahaan : {job['perusahaan'][:45]}", fill="#E2E8F0", font=f_sub)
    y += 60
    draw.text((60, y), f"Penempatan : {job['kota']}", fill="#38BDF8", font=f_sub)

    y += 100
    draw.line([(60, y), (w - 60, y)], fill="#334155", width=3)
    y += 40
    draw.text((60, y), "KUALIFIKASI / RINGKASAN:", fill="#94A3B8", font=f_small)
    y += 45
    for k in job.get("kualifikasi_singkat", [])[:4]:
        draw.text((60, y), f"• {k[:55]}", fill="#F1F5F9", font=f_body)
        y += 50

    y += 30
    draw.text((60, y), "CARA MELAMAR:", fill="#94A3B8", font=f_small)
    y += 45
    draw.text((60, y), job.get("cara_melamar", "Cek tautan sumber resmi")[:60], fill="#FDE047", font=f_body)

    # Footer sumber & tanggal
    draw.rectangle([0, h - 120, w, h], fill="#1E293B")
    date_str = datetime.now().strftime("%d %b %Y")
    draw.text((60, h - 85), f"Sumber: {source_url[:65]}", fill="#CBD5E1", font=f_small)
    draw.text((60, h - 45), f"Diindeks: {date_str} | Waspada penipuan berkedok rekrutmen!", fill="#94A3B8", font=f_small)

    img.save(output_path)
    return output_path


def post_to_facebook_page(image_path, caption):
    url = f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/photos"
    with open(image_path, "rb") as img:
        files = {"source": img}
        data = {"caption": caption, "access_token": FB_PAGE_TOKEN}
        r = requests.post(url, data=data, files=files, timeout=60)
        r.raise_for_status()
        photo_id = r.json().get("id")
        print(f"[FB] Berhasil post photo_id: {photo_id}")
        return photo_id


def get_fb_photo_url(photo_id):
    # Mengambil URL publik gambar dari FB agar bisa dipakai Threads API
    url = f"https://graph.facebook.com/v21.0/{photo_id}"
    params = {"fields": "images", "access_token": FB_PAGE_TOKEN}
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    images = r.json().get("images", [])
    return images[0]["source"] if images else None


def post_to_threads(image_url, caption):
    if not (THREADS_USER_ID and THREADS_ACCESS_TOKEN and image_url):
        print("[Threads] Dilewati (token/user_id belum diisi).")
        return
    # Langkah 1: Buat media container
    create_url = f"https://graph.threads.net/v1.0/{THREADS_USER_ID}/threads"
    payload = {
        "media_type": "IMAGE",
        "image_url": image_url,
        "text": caption[:490],  # Batas karakter Threads 500 karakter
        "access_token": THREADS_ACCESS_TOKEN,
    }
    r1 = requests.post(create_url, data=payload, timeout=30)
    r1.raise_for_status()
    creation_id = r1.json()["id"]

    # Langkah 2: Publish container
    pub_url = f"https://graph.threads.net/v1.0/{THREADS_USER_ID}/threads_publish"
    r2 = requests.post(
        pub_url,
        data={"creation_id": creation_id, "access_token": THREADS_ACCESS_TOKEN},
        timeout=30,
    )
    r2.raise_for_status()
    print(f"[Threads] Berhasil post ID: {r2.json().get('id')}")


def main():
    posted = load_posted()
    results = search_google_jobs()
    count = 0

    for item in results:
        if count >= MAX_POST_PER_RUN:
            break
        link = item.get("link", "")
        if not link or link in posted:
            continue

        job = extract_and_filter_with_ai(
            item.get("title", ""), item.get("snippet", ""), link
        )
        if not job:
            continue

        caption = build_caption(job)
        poster_path = generate_poster(job, link)

        photo_id = post_to_facebook_page(poster_path, caption)
        fb_img_url = get_fb_photo_url(photo_id)
        post_to_threads(fb_img_url, caption)

        posted.append(link)
        count += 1

    save_posted(posted)
    print(f"Selesai. Total posting baru: {count}")


if __name__ == "__main__":
    main()
