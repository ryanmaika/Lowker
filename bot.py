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
SERPER_API_KEY = os.environ["SERPER_API_KEY"].strip()
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip()
FB_PAGE_ID = (os.environ.get("FB_PAGE_ID") or "").strip()
FB_PAGE_TOKEN = (os.environ.get("FB_PAGE_TOKEN") or "").strip()
MAKE_WEBHOOK_URL = (os.environ.get("MAKE_WEBHOOK_URL") or "").strip()

# Meta Threads API Resmi
THREADS_USER_ID = (os.environ.get("THREADS_USER_ID") or "").strip()
THREADS_ACCESS_TOKEN = (os.environ.get("THREADS_ACCESS_TOKEN") or "").strip()

POSTED_FILE = "posted.json"
MIN_IMAGE_WIDTH = 400
MIN_IMAGE_HEIGHT = 400

# Kecualikan portal besar yang selalu 403 di server GitHub Actions
JATIM_QUERY = (
    '("lowongan kerja" OR "loker" OR "hiring" OR "we are hiring" OR "need urgently" OR "lowker") '
    '("Jawa Timur" OR "Surabaya" OR "Sidoarjo" OR "Malang" OR "Gresik" '
    'OR "Kediri" OR "Mojokerto" OR "Jember" OR "Banyuwangi" OR "Pasuruan" '
    'OR "Madiun" OR "Blitar" OR "Probolinggo" OR "Tuban" OR "Lamongan" OR "Bojonegoro" '
    'OR "Batu" OR "Bangkalan" OR "Bondowoso" OR "Jombang" OR "Lumajang" '
    'OR "Magetan" OR "Nganjuk" OR "Ngawi" OR "Pacitan" OR "Pamekasan" '
    'OR "Ponorogo" OR "Sampang" OR "Situbondo" OR "Sumenep" OR "Trenggalek" '
    'OR "Tulungagung") '
    '-site:id.jobstreet.com -site:id.jooble.org -site:id.indeed.com -site:jatimloker.com '
    '-site:dealls.com -site:kalibrr.com -site:karir.com '
    '-site:loker.id -site:disnakerja.com -site:linkedin.com/jobs -site:glints.com/id'
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}

client = genai.Client(api_key=GEMINI_API_KEY)


def load_posted():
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
        "tbs": "qdr:d",
        "num": 10,
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=30)
    if not resp.ok:
        print(f"[Serper Error {resp.status_code}]: {resp.text}")
        resp.raise_for_status()
    return resp.json().get("organic", [])


def fetch_page_data(page_url, poster_output="poster.jpg"):
    if "google.com/goto" in page_url or "google.com/sorry" in page_url:
        print(f"[Info] URL redirect Google, lanjut pakai title & snippet: {page_url}")
        return "", [], None

    try:
        r = requests.get(page_url, headers=HEADERS, timeout=20)
        if r.status_code == 429 or "google.com/sorry" in r.url:
            print(f"[Skip Scraping] Website membatasi akses IP server: {page_url}")
            return "", [], None
        r.raise_for_status()
    except Exception as e:
        print(f"[Info] Tidak bisa membuka halaman {page_url}: {e}")
        return "", [], None

    soup = BeautifulSoup(r.text, "html.parser")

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

    bad_keywords = [
        "logo", "icon", "avatar", "favicon", ".svg",
        "banner-iklan", "og-default", "default.", "placeholder"
    ]

    candidates = []
    for meta_attr in [
        {"property": "og:image"},
        {"name": "twitter:image"},
        {"property": "og:image:url"},
    ]:
        tag = soup.find("meta", attrs=meta_attr)
        if tag and tag.get("content"):
            full_url = urljoin(page_url, tag["content"].strip())
            if not any(bad in full_url.lower() for bad in bad_keywords):
                candidates.append(full_url)

    container = soup.find("article") or soup.find("main") or soup
    for img in container.find_all("img"):
        src = img.get("data-src") or img.get("data-lazy-src") or img.get("src")
        if not src:
            continue
        full_url = urljoin(page_url, src.strip())
        if any(bad in full_url.lower() for bad in bad_keywords):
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
        print(f"[Info] Tidak ada poster asli di {page_url}, lanjut mode teks + email/link.")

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
        model="gemini-3.5-flash-lite",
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


def has_valid_email(job):
    email = str(job.get("email_lamaran", "")).strip()
    if not email:
        return False
    low = email.lower()
    if "tidak tertera" in low or "@" not in email:
        return False
    return True


def build_fb_caption(job, has_poster, link):
    if has_poster:
        cara_melamar = "Kualifikasi & Cara Melamar: Ikuti Petunjuk Pada Poster"
    elif has_valid_email(job):
        cara_melamar = f"Alamat email pengiriman lamaran kerja : {job['email_lamaran'].strip()}"
    else:
        cara_melamar = f"Informasi lengkap di : {link}"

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


def build_threads_caption(job, has_poster, link):
    if has_poster:
        cara = "Kualifikasi & Cara Melamar: Cek Poster"
    elif has_valid_email(job):
        cara = f"Email lamaran: {job['email_lamaran'].strip()}"
    else:
        cara = f"Informasi lengkap di : {link}"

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
    if not (FB_PAGE_ID and FB_PAGE_TOKEN):
        print("[FB] Dilewati (FB_PAGE_ID / FB_PAGE_TOKEN belum diisi).")
        return False, None

    if image_path:
        url = f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/photos"
        with open(image_path, "rb") as img:
            r = requests.post(
                url,
                data={"caption": caption, "access_token": FB_PAGE_TOKEN},
                files={"source": img},
                timeout=60,
            )
        if not r.ok:
            print(f"[FB Error FOTO {r.status_code}]: {r.text}")
            return False, None
        photo_id = r.json().get("id")
        print(f"[FB] Berhasil post FOTO photo_id: {photo_id}")
        return True, photo_id
    else:
        url = f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/feed"
        r = requests.post(
            url,
            data={"message": caption, "access_token": FB_PAGE_TOKEN},
            timeout=60,
        )
        if not r.ok:
            print(f"[FB Error TEKS {r.status_code}]: {r.text}")
            return False, None
        post_id = r.json().get("id")
        print(f"[FB] Berhasil post TEKS post_id: {post_id}")
        return True, None


def post_to_make_webhook(message, link=""):
    if not MAKE_WEBHOOK_URL:
        print("[Make.com] Dilewati (MAKE_WEBHOOK_URL belum diisi).")
        return False

    payload = {
        "message": message,
        "link": link,
    }
    try:
        r = requests.post(MAKE_WEBHOOK_URL, json=payload, timeout=30)
        if not r.ok:
            print(f"[Make.com Error {r.status_code}]: {r.text}")
            return False
        print("[Make.com] Berhasil kirim ke Webhook Make.com -> Facebook Page.")
        return True
    except Exception as e:
        print(f"[Make.com Error]: {e}")
        return False


def get_fb_photo_url(photo_id):
    if not photo_id:
        return None
    try:
        url = f"https://graph.facebook.com/v21.0/{photo_id}"
        params = {"fields": "images", "access_token": FB_PAGE_TOKEN}
        r = requests.get(url, params=params, timeout=30)
        if not r.ok:
            print(f"[FB Error Get Photo URL {r.status_code}]: {r.text}")
            return None
        images = r.json().get("images", [])
        return images[0]["source"] if images else None
    except Exception as e:
        print(f"[FB Error Get Photo URL]: {e}")
        return None


def post_to_threads(caption, image_url=None):
    if not (THREADS_USER_ID and THREADS_ACCESS_TOKEN):
        print("[Threads] Dilewati (THREADS_USER_ID / THREADS_ACCESS_TOKEN belum diisi).")
        return False

    # Langkah 1: Buat Media Container
    create_url = f"https://graph.threads.net/v1.0/{THREADS_USER_ID}/threads"
    payload = {
        "text": caption[:500],
        "access_token": THREADS_ACCESS_TOKEN,
    }
    if image_url:
        payload["media_type"] = "IMAGE"
        payload["image_url"] = image_url
        mode = "FOTO"
    else:
        payload["media_type"] = "TEXT"
        mode = "TEKS"

    r_create = requests.post(create_url, data=payload, timeout=30)
    if not r_create.ok:
        print(f"[Threads Error Create Container {r_create.status_code}]: {r_create.text}")
        return False

    creation_id = r_create.json().get("id")
    if not creation_id:
        print(f"[Threads Error] Tidak mendapat creation_id: {r_create.text}")
        return False

    if image_url:
        time.sleep(5)

    # Langkah 2: Publish Container
    publish_url = f"https://graph.threads.net/v1.0/{THREADS_USER_ID}/threads_publish"
    publish_payload = {
        "creation_id": creation_id,
        "access_token": THREADS_ACCESS_TOKEN,
    }
    r_pub = requests.post(publish_url, data=publish_payload, timeout=30)
    if not r_pub.ok:
        print(f"[Threads Error Publish {r_pub.status_code}]: {r_pub.text}")
        return False

    post_id = r_pub.json().get("id")
    print(f"[Threads] Berhasil post ({mode}) post_id: {post_id}")
    return True


def main():
    posted = load_posted()
    results = search_google_jobs()
    count = 0

    for item in results:
        link = item.get("link", "")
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

            job_key = make_job_key(job)
            if job_key in posted["jobs"]:
                print(f"[Skip Duplikat] Lowongan sudah pernah diposting: {job_key}")
                posted["urls"].append(link)
                continue

            if count > 0:
                jeda = random.randint(120, 240)
                print(f"[Jeda] Menunggu {jeda} detik sebelum posting berikutnya...")
                time.sleep(jeda)

            has_poster = poster_path is not None
            fb_caption = build_fb_caption(job, has_poster, link)

            fb_ok = False
            threads_ok = False
            fb_img_url = None

            # 1. Coba posting ke Facebook via Graph API
            try:
                fb_ok, photo_id = post_to_facebook_page(fb_caption, image_path=poster_path)
                if fb_ok and photo_id:
                    fb_img_url = get_fb_photo_url(photo_id)
            except Exception as e:
                print(f"[FB] Dilewati karena error: {e}")

            # 1b. Jika Graph API FB gagal/tidak aktif, kirim via Make.com Webhook
            if not fb_ok and MAKE_WEBHOOK_URL:
                try:
                    make_caption = build_fb_caption(job, False, link)
                    fb_ok = post_to_make_webhook(make_caption, link=link)
                except Exception as e:
                    print(f"[Make.com] Dilewati karena error: {e}")

            # 2. Tetap lanjut posting ke Threads meskipun FB gagal
            try:
                # Jika FB gagal upload foto, ubah caption Threads agar tidak menulis "Cek Poster"
                threads_has_poster = fb_img_url is not None
                threads_caption = build_threads_caption(job, threads_has_poster, link)
                threads_ok = post_to_threads(threads_caption, image_url=fb_img_url)
            except Exception as e:
                print(f"[Threads] Dilewati karena error: {e}")

            # Simpan ke posted.json jika minimal salah satu platform berhasil
            if fb_ok or threads_ok:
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
