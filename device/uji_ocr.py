"""uji_ocr.py - Benchmark OCR offline di MaixCAM (alat bantu dev, bukan aplikasi).

Tidak dicantumkan di app.yaml. Menjalankan pipeline OCR yang SAMA dengan
main.py pada gambar uji, lalu membandingkan varian praproses dan pemotongan
petak, sehingga tuning bisa diukur, bukan ditebak.

Contoh di alat (aplikasi utama harus dimatikan agar NPU tidak bentrok):

    cd /root/ocr_tests
    python3 uji_ocr.py --img word_doc_test.png --harapan word_doc_test.txt
    python3 uji_ocr.py --img word_doc_test.png --harapan word_doc_test.txt \
        --mud /root/OCR/pp_ocr_640.mud

Output: satu blok per varian berisi teks mentah dan skor akurasi kata/karakter
terhadap teks harapan.
"""

import difflib
import os
import re
import sys
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

# main.py tinggal di folder aplikasi; harness boleh dijalankan dari mana saja.
APP_MAIN_DIR = os.environ.get("SIGAP_APP_DIR", "/maixapp/apps/aplikasi_utama")
if APP_MAIN_DIR not in sys.path:
    sys.path.insert(0, APP_MAIN_DIR)

from maix import image, nn

import main as app  # noqa: E402  (butuh sys.path di atas)

SIAPKAN_ASLI = app.siapkan_ocr


class ShimModel:
    def __init__(self, ocr):
        self.ocr = ocr


def siapkan_polos(img, ocr, jarak=None):
    """Resize + letterbox ke input OCR tanpa penajaman/CLAHE."""
    try:
        w, h = ocr.input_width(), ocr.input_height()
    except Exception:
        w, h = 640, 640
    if not w or not h:
        w, h = 640, 640
    w0, h0 = img.width(), img.height()
    skala = min(w / float(w0), h / float(h0))
    nw = max(1, int(round(w0 * skala)))
    nh = max(1, int(round(h0 * skala)))
    ox, oy = (w - nw) // 2, (h - nh) // 2
    target = getattr(image.Format, "FMT_BGR888", None)
    if target is None:
        target = image.Format.FMT_RGB888
    kecil = img.resize(nw, nh)
    try:
        if kecil.format() != target:
            kecil = kecil.to_format(target)
    except Exception:
        pass
    kanvas = image.Image(w, h, target)
    kanvas.draw_rect(0, 0, w, h, image.COLOR_BLACK, thickness=-1)
    kanvas.draw_image(ox, oy, kecil)
    return kanvas


def normalisasi(teks):
    teks = (teks or "").lower()
    teks = re.sub(r"[^a-z0-9 ]+", " ", teks)
    return re.sub(r"\s+", " ", teks).strip()


def akurasi_kata(harapan, hasil):
    a, b = normalisasi(harapan).split(), normalisasi(hasil).split()
    if not a:
        return 0.0
    # Jarak edit pada level kata (Levenshtein).
    d = list(range(len(b) + 1))
    for i, wa in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, wb in enumerate(b, 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (wa != wb))
            prev = cur
    return max(0.0, 1.0 - d[len(b)] / float(len(a)))


def akurasi_karakter(harapan, hasil):
    # autojunk harus False: pada string panjang, difflib menganggap karakter
    # umum (termasuk spasi) sebagai junk sehingga skornya menyesatkan.
    return difflib.SequenceMatcher(
        None, normalisasi(harapan), normalisasi(hasil),
        autojunk=False).ratio()


def skor_rata(kotak):
    """Rata-rata skor keyakinan OCR, dibobot panjang teks."""
    total = bobot = 0.0
    for k in kotak:
        panjang = len(k.get("teks", ""))
        total += k.get("skor", 0.0) * panjang
        bobot += panjang
    return total / bobot if bobot else 0.0


def jalankan_varian(nama, img, ocr, petak, tajam, jarak):
    app.PETAK_OCR = petak
    app.PENAJAMAN_OCR = tajam  # A/B penajaman tetap bisa diuji dari harness
    app.siapkan_ocr = SIAPKAN_ASLI if tajam else siapkan_polos
    mulai = time.time()
    kotak, n = app._ocr_frame(ShimModel(ocr), img, jarak=jarak)
    waktu = time.time() - mulai
    kotak.sort(key=lambda k: (round(k["box"][1] / 24.0), k["box"][0]))
    teks = " | ".join(k["teks"] for k in kotak)
    return nama, teks, n, waktu, skor_rata(kotak)


def argumen(nama, bawaan=None):
    if nama in sys.argv:
        i = sys.argv.index(nama)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return bawaan


def main():
    jalur_img = argumen("--img")
    jalur_harapan = argumen("--harapan")
    mud = argumen("--mud", "/root/OCR/pp_ocr_640_en.mud")
    jarak = argumen("--jarak")
    jarak = float(jarak) if jarak else None
    if not jalur_img:
        print("pakai: python3 uji_ocr.py --img GAMBAR [--harapan TEKS] "
              "[--mud FILE.mud] [--jarak CM]")
        return 1

    harapan = ""
    if jalur_harapan and os.path.exists(jalur_harapan):
        with open(jalur_harapan, "r", encoding="utf-8", errors="replace") as f:
            harapan = f.read()

    img = image.load(jalur_img)
    if img is None:
        print("gagal memuat %s" % jalur_img)
        return 1
    ocr = nn.PP_OCR(mud)
    print("IMG %s (%dx%d)  MUD %s  JARAK %s"
          % (jalur_img, img.width(), img.height(), mud, jarak))

    varian = [
        ("baseline     (petak+tajam)", True, True),
        ("polos        (petak)      ", True, False),
        ("frame_penuh  (tajam)      ", False, True),
        ("frame_penuh  (polos)      ", False, False),
    ]
    for nama, petak, tajam in varian:
        nama, teks, n, waktu, skor = jalankan_varian(
            nama, img, ocr, petak, tajam, jarak)
        print("\n== %s ==  kotak=%d  waktu=%.1fs  skor=%.3f"
              % (nama, n, waktu, skor))
        print("TEKS: %s" % teks)
        if harapan:
            print("AKURASI kata=%.3f  karakter=%.3f"
                  % (akurasi_kata(harapan, teks),
                     akurasi_karakter(harapan, teks)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
