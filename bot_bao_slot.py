import base64
import hashlib
import html
import json
import os
import random
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import ddddocr
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageEnhance
from playwright.sync_api import sync_playwright

# ================= CẤU HÌNH TỰ ĐỘNG =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = "5883664917"
IUH_USER = os.environ.get("IUH_USER", "")
IUH_PASS = os.environ.get("IUH_PASS", "")
# ====================================================

URL_BASE = "https://doantn.iuh.edu.vn"
URL_LOGIN = f"{URL_BASE}/login.html"
URL_DANH_SACH = f"{URL_BASE}/doanvien.html@211@Tra-cuu"

CHU_KY_QUET = 15          # Quét mỗi 15 giây (có lệch ngẫu nhiên +-3s)
THOI_GIAN_CHAY = 340 * 60   # Mỗi phiên trực ~5 giờ 40 phút (GitHub cho tối đa 6 giờ), phiên sau nối tiếp ngay
BAO_CAO_LUC = (23, 59)    # Báo cáo định kỳ 1 lần mỗi ngày vào 23:59 (giờ VN)
BAO_CAO_TRE_TOI_DA = 3 * 3600   # Lỡ mốc 23:59 (bot gián đoạn) thì báo bù, nhưng quá 3 tiếng thì bỏ
SO_LAN_DANG_NHAP = 6      # Tổng số lần thử đăng nhập tối đa trong MỘT lần chạy
NGUONG_BAO_LOI = 25 * 60  # Lỗi kéo dài quá 25 phút mới báo Telegram
NHAC_LAI_LOI = 3 * 3600   # Lỗi vẫn còn thì 3 tiếng nhắc lại 1 lần
FILE_TRANG_THAI = Path("trang_thai.json")
FILE_COOKIE = Path("cookies.json")
MUI_GIO_VN = timezone(timedelta(hours=7))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MARKER_BANG = "Hoạt động(T/gia)"

# Chỉ giữ lại các nhãn cần hiển thị gọn trong tin nhắn
NHAN_CAN_LAY = (
    (("thời gian", "thời hạn", "ngày", "tập trung"), "🕒"),
    (("địa điểm",), "📍"),
)
SELECTOR_HOP_THOAI = (".modal-body:visible", ".swal2-html-container:visible", "[role='dialog']:visible")
SO_LAN_LAY_CHI_TIET_TOI_DA = 6   # mỗi hoạt động thử lấy thông tin ngắn tối đa ngần này lần
THOI_GIAN_CAP_NHAT_TIN = 24 * 3600   # Tin đã gửi được tự sửa theo số liệu mới trong ngần này giây
KHOA_BAO_CAO = "__bao_cao__"

ocr = ddddocr.DdddOcr(show_ad=False)
NGAN_SACH = {"dang_nhap": SO_LAN_DANG_NHAP}


class SaiTaiKhoan(Exception):
    """Web báo sai tài khoản/mật khẩu: dừng ngay, không thử tiếp để tránh khóa tài khoản."""


class DangNhapThatBai(Exception):
    """Hết số lần thử đăng nhập của phiên chạy này."""


def chuan_hoa(chu):
    return unicodedata.normalize("NFC", chu or "")


def log(*args):
    print(f"{datetime.now(MUI_GIO_VN):%H:%M:%S}", *args, flush=True)


# ---------------------------------------------------------------- Telegram
def cat_ngan(noi_dung, gioi_han=4000):
    """Telegram chỉ cho tối đa 4096 ký tự một tin."""
    if len(noi_dung) <= gioi_han:
        return noi_dung
    return noi_dung[:gioi_han].rsplit("\n", 1)[0] + "\n…"


def gui_tin_id(noi_dung, im_lang=False):
    """Gửi tin nhắn Telegram. Thành công trả về message_id, thất bại trả về None.
    im_lang=True: tin vẫn hiện trong chat nhưng không phát chuông (dùng cho báo cáo định kỳ)."""
    if not BOT_TOKEN:
        return None
    noi_dung = cat_ngan(noi_dung)
    for lan in range(3):
        try:
            res = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={"chat_id": CHAT_ID, "text": noi_dung, "parse_mode": "HTML", "disable_web_page_preview": True,
                      "disable_notification": bool(im_lang)},
                timeout=15,
            )
            if res.status_code == 200:
                try:
                    return int(res.json()["result"]["message_id"])
                except Exception:
                    return 0            # gửi được nhưng không đọc được mã tin (sẽ không tự sửa được)
            if res.status_code == 429:
                try:
                    cho = int(res.json().get("parameters", {}).get("retry_after", 3))
                except Exception:
                    cho = 3
                time.sleep(min(cho, 30))
                continue
            log("Telegram trả mã", res.status_code)
        except Exception as e:
            # Không in nguyên lỗi vì trong đó có token
            log("Telegram lỗi:", type(e).__name__)
        time.sleep(1 + lan)
    return None


def gui_tin(noi_dung):
    """Gửi tin nhắn Telegram và trả về True nếu gửi thành công"""
    return gui_tin_id(noi_dung) is not None


def sua_tin(message_id, noi_dung):
    """Sửa nội dung một tin đã gửi. Trả về 'ok', 'gone' (tin không còn/không sửa được nữa) hoặc 'loi' (thử lại lần quét sau)."""
    if not BOT_TOKEN:
        return "loi"
    try:
        res = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText",
            json={"chat_id": CHAT_ID, "message_id": message_id, "text": cat_ngan(noi_dung),
                  "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception as e:
        log("Telegram lỗi khi sửa tin:", type(e).__name__)
        return "loi"
    if res.status_code == 200:
        return "ok"
    try:
        mo_ta = str(res.json().get("description", ""))
    except Exception:
        mo_ta = ""
    thap = mo_ta.lower()
    if res.status_code == 400:
        if "not modified" in thap:
            return "ok"
        if "not found" in thap or "can't be edited" in thap or "message_id_invalid" in thap:
            return "gone"
    if res.status_code == 429:
        try:
            time.sleep(min(int(res.json().get("parameters", {}).get("retry_after", 3)), 5))
        except Exception:
            pass
    log("Telegram từ chối sửa tin:", res.status_code, mo_ta[:80])
    return "loi"


# ---------------------------------------------------------------- Trang web
def lay_html_an_toan(page, so_lan=6):
    """Đợi trang tải xong rồi mới lấy HTML. Nếu trang đang tự chuyển hướng thì thử lại."""
    for _ in range(so_lan):
        try:
            page.wait_for_load_state("load", timeout=15000)
            return page.content()
        except Exception:
            time.sleep(1.0)
    return ""


def tai_trang_danh_sach(page):
    page.goto(URL_DANH_SACH, wait_until="domcontentloaded", timeout=30000)
    return lay_html_an_toan(page)


def da_dang_nhap(noi_dung):
    """Đã đăng nhập nếu thấy bảng hoạt động, hoặc các tab của trang Đoàn viên mà không còn form đăng nhập."""
    n = chuan_hoa(noi_dung)
    if MARKER_BANG in n:
        return True
    if "security_code" in n:
        return False
    return any(k in n for k in ("Đăng ký tham gia", "Thông tin Đoàn phí", "Hoạt động đã tham gia"))


def doc_thong_bao_loi(html_text):
    soup = BeautifulSoup(html_text or "", "html.parser")
    for tag in soup.find_all(class_=re.compile(r"alert|error|danger|warning|msg", re.I)):
        chu = " ".join(chuan_hoa(tag.get_text(" ")).split())
        if chu:
            return chu[:120]
    return ""


def la_sai_tai_khoan(chu):
    chu = chuan_hoa(chu).lower()
    return bool(
        re.search(r"mật khẩu|tài khoản|mssv|tên đăng nhập|password", chu)
        and re.search(r"sai|không đúng|không chính xác|không tồn tại|khóa|incorrect|invalid", chu)
    )


# ---------------------------------------------------------------- Captcha
def xu_ly_anh_captcha(img_bytes):
    """Ghép nền trắng, phóng to 2.5x và tăng tương phản chuẩn"""
    im = Image.open(BytesIO(img_bytes)).convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    out = Image.alpha_composite(bg, im).convert("L")
    out = out.resize((int(out.width * 2.5), int(out.height * 2.5)), Image.Resampling.LANCZOS)
    out = ImageEnhance.Contrast(out).enhance(2.2)
    buf = BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def anh_nen_trang(img_bytes):
    """Chỉ ghép nền trắng, giữ nguyên kích thước (một cách xử lý khác để đọc OCR)"""
    im = Image.open(BytesIO(img_bytes)).convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    buf = BytesIO()
    Image.alpha_composite(bg, im).convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def trich_xuat_anh_captcha(page):
    """Lấy ảnh trực tiếp từ thẻ img trên trình duyệt bằng Canvas, lỗi thì chụp ảnh phần tử"""
    try:
        data_url = page.evaluate("""() => {
            const img = document.querySelector("img[src*='captcha']");
            if (!img || !img.complete || img.naturalWidth === 0) return "";
            const canvas = document.createElement("canvas");
            canvas.width = img.naturalWidth;
            canvas.height = img.naturalHeight;
            const ctx = canvas.getContext("2d");
            ctx.fillStyle = "#FFFFFF";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.drawImage(img, 0, 0);
            return canvas.toDataURL("image/png");
        }""")
        if data_url and "," in data_url:
            return base64.b64decode(data_url.split(",", 1)[1])
    except Exception:
        pass
    try:
        return page.locator("img[src*='captcha']").first.screenshot(timeout=5000)
    except Exception:
        return b""


def doc_captcha(img_bytes, lan):
    """Thử 2 cách xử lý ảnh (đổi thứ tự theo lần thử), lấy kết quả đủ đúng 5 ký tự."""
    cach = [xu_ly_anh_captcha, anh_nen_trang]
    if lan % 2 == 0:
        cach.reverse()
    tho = ""
    for f in cach:
        try:
            tho = ocr.classification(f(img_bytes)).strip()
        except Exception:
            continue
        ma = re.sub(r"[^a-zA-Z0-9]", "", tho)
        if len(ma) == 5:
            return ma, tho
    return "", tho


# ---------------------------------------------------------------- Đăng nhập
def dong_context(context):
    try:
        if context:
            context.close()
    except Exception:
        pass


def luu_phien(context):
    FILE_COOKIE.write_text(json.dumps(context.storage_state()), encoding="utf-8")


def xoa_phien_da_luu():
    try:
        FILE_COOKIE.unlink(missing_ok=True)
    except Exception:
        pass


def khoi_phuc_phien(browser):
    """Dùng lại phiên đăng nhập đã lưu. Còn hạn thì khỏi đăng nhập + giải Captcha lại."""
    if not FILE_COOKIE.exists():
        return None
    context = None
    try:
        du_lieu = json.loads(FILE_COOKIE.read_text(encoding="utf-8"))
        if isinstance(du_lieu, list):          # định dạng cũ: chỉ có danh sách cookie
            du_lieu = {"cookies": du_lieu, "origins": []}
        context = browser.new_context(storage_state=du_lieu, ignore_https_errors=True, user_agent=USER_AGENT)
        context.set_default_timeout(20000)
        page = context.new_page()
        noi_dung = tai_trang_danh_sach(page)
        if da_dang_nhap(noi_dung):
            return context, page, noi_dung
    except Exception as e:
        log("Không dùng lại được phiên cũ:", type(e).__name__)
    dong_context(context)
    xoa_phien_da_luu()
    return None


def thu_dang_nhap_mot_lan(browser, lan):
    """Thử đăng nhập 1 lần. Thành công trả về ((context, page, html), ''), thất bại trả về (None, lý do)."""
    context = browser.new_context(ignore_https_errors=True, user_agent=USER_AGENT)
    context.set_default_timeout(20000)
    page = context.new_page()
    thong_bao = []
    page.on("dialog", lambda d: (thong_bao.append(d.message), d.accept()))
    ly_do = "Không tải được trang đăng nhập"
    try:
        page.goto(URL_LOGIN, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_selector("#frmLogin", timeout=15000)
        page.wait_for_function(
            "() => { const img = document.querySelector(\"img[src*='captcha']\"); return img && img.complete && img.naturalWidth > 10; }",
            timeout=15000,
        )
        time.sleep(random.uniform(0.8, 1.5))

        raw_bytes = trich_xuat_anh_captcha(page)
        if not raw_bytes:
            ly_do = "Không lấy được ảnh Captcha"
        else:
            ma_captcha, raw_text = doc_captcha(raw_bytes, lan)
            if not ma_captcha:
                ly_do = f"OCR đọc chưa đủ 5 ký tự: '{raw_text}'"
            else:
                page.fill("input[name='mssv']", IUH_USER)
                time.sleep(0.3)
                page.fill("input[name='password']", IUH_PASS)
                time.sleep(0.3)
                page.fill("input[name='security_code']", ma_captcha)
                time.sleep(0.4)
                page.click("input[name='btLogin'], button[name='btLogin']")
                try:
                    page.wait_for_url(lambda u: "login" not in u.lower(), timeout=12000)
                except Exception:
                    pass        # vẫn ở trang login (sai captcha) hoặc đăng nhập kiểu ajax
                time.sleep(1.0)
                loi_tren_trang = doc_thong_bao_loi(lay_html_an_toan(page, 2))

                noi_dung = tai_trang_danh_sach(page)
                if da_dang_nhap(noi_dung):
                    return (context, page, noi_dung), ""

                loi = " | ".join([t for t in thong_bao + [loi_tren_trang] if t])
                if la_sai_tai_khoan(loi):
                    raise SaiTaiKhoan(f"Web báo sai tài khoản/mật khẩu: {loi}. Bot dừng thử để tránh khóa tài khoản.")
                ly_do = f"Web báo: {loi}" if loi else f"Sai Captcha ({ma_captcha})"
    except SaiTaiKhoan:
        dong_context(context)
        raise
    except Exception as e:
        ly_do = f"Lỗi: {type(e).__name__}: {str(e)[:100]}"
    dong_context(context)
    return None, ly_do


def dang_nhap_sach(browser):
    """Đăng nhập mới. Giới hạn tổng số lần thử, giãn cách tăng dần để không dồn dập vào trang trường."""
    if not IUH_USER or not IUH_PASS:
        raise RuntimeError("Thiếu IUH_USER hoặc IUH_PASS trong GitHub Secrets!")

    ly_do_cuoi = "Chưa thử"
    lan = 0
    while NGAN_SACH["dang_nhap"] > 0:
        NGAN_SACH["dang_nhap"] -= 1
        lan += 1
        kq, ly_do = thu_dang_nhap_mot_lan(browser, lan)
        if kq:
            context, page, noi_dung = kq
            try:
                luu_phien(context)
            except Exception as e:
                log("Không lưu được phiên:", type(e).__name__)
            log(f"Đăng nhập OK ở lần thử {lan}")
            return context, page, noi_dung
        ly_do_cuoi = ly_do
        log(f"Đăng nhập lần {lan} chưa được: {ly_do}")
        if NGAN_SACH["dang_nhap"] > 0:
            time.sleep(min(4 * lan, 20) + random.uniform(0, 3))

    raise DangNhapThatBai(f"Đăng nhập thất bại sau {lan} lần thử. Lý do cuối: {ly_do_cuoi}")


def mo_phien(browser):
    kq = khoi_phuc_phien(browser)
    if kq:
        log("Dùng lại phiên đăng nhập đã lưu")
        return kq
    return dang_nhap_sach(browser)


# ---------------------------------------------------------------- Đọc bảng
def phan_tich_bang(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    ung_vien = [t for t in soup.find_all("table") if MARKER_BANG in chuan_hoa(t.get_text())]
    if not ung_vien:
        return []
    target_table = min(ung_vien, key=lambda t: len(t.get_text()))   # bảng trong cùng, không phải bảng bao ngoài

    ket_qua = []
    for row in target_table.find_all("tr"):
        cols = [" ".join(chuan_hoa(col.get_text(" ", strip=True)).split())
                for col in row.find_all(["td", "th"], recursive=False)]
        if len(cols) >= 6 and cols[0].lower() not in ("tt", "stt"):
            stt, ten_hd, hoc_ky, diem, han_dk, trang_thai = cols[:6]
            da_dk = None
            tong_slot = None
            con_cho = 0

            so = re.findall(r"\((\d+)\s*/\s*(\d+)\)", ten_hd)
            if so:
                da_dk = int(so[-1][0])
                tong_slot = int(so[-1][1])
                con_cho = max(tong_slot - da_dk, 0)
            elif "đã đủ số lượng" not in trang_thai.lower():
                con_cho = 1

            ten_sach = re.sub(r"\(\d+\s*/\s*(\d+)\)", "", ten_hd).strip()
            ket_qua.append({
                "id": ten_sach,
                "ten": f"{ten_sach} ({diem}đ - Hạn: {han_dk})",
                "da_dk": da_dk,
                "tong_slot": tong_slot,
                "con_cho": con_cho,
            })
    return ket_qua


# ---------------------------------------------------------------- Thông tin ngắn của hoạt động
def tach_dong_chi_tiet(chu):
    """Tách nội dung hộp thoại thành từng dòng gọn gàng."""
    chu = chuan_hoa(chu).replace("\r", "")
    dong = [" ".join(d.split()) for d in chu.split("\n")]
    dong = [d for d in dong if d]
    if len(dong) == 1:      # nội dung dính thành 1 dòng: tách tại " - Nhãn:" (không tách khoảng giờ như 08h00 - 11h30)
        dong = re.split(r"\s+-\s+(?=[^\d\s][^:]{1,60}:)", dong[0])
    return [d[:300] for d in dong][:12]


def doc_hop_thoai(p, timeout=8.0):
    """Đợi hộp thoại hiện ra và có chữ (nội dung có thể nạp chậm), trả về chữ trong hộp thoại."""
    han = time.time() + timeout
    while time.time() < han:
        for sel in SELECTOR_HOP_THOAI:
            try:
                loc = p.locator(sel)
                if loc.count() > 0:
                    chu = loc.first.inner_text(timeout=3000).strip()
                    if chu:
                        return chu
            except Exception:
                pass
        time.sleep(0.5)
    return ""


def lay_chi_tiet_hoat_dong(context, ten):
    """Mở trang danh sách trên một tab riêng, bấm vào tên hoạt động, đọc hộp thoại 'Thông tin ngắn'."""
    p = context.new_page()
    try:
        p.goto(URL_DANH_SACH, wait_until="domcontentloaded", timeout=30000)
        if not lay_html_an_toan(p, 3):
            raise RuntimeError("Không tải được trang danh sách")
        da_bam = False
        for kieu in ("NFC", "NFD"):
            lk = p.locator("a", has_text=unicodedata.normalize(kieu, ten)[:40])
            if lk.count() > 0:
                lk.first.click(timeout=8000)
                da_bam = True
                break
        if not da_bam:
            raise RuntimeError("Không thấy tên hoạt động để bấm")
        chu = doc_hop_thoai(p)
        if not chu:
            raise RuntimeError("Hộp thoại không hiện nội dung")
        return tach_dong_chi_tiet(chu)
    finally:
        dong_context(p)


def cap_nhat_chi_tiet(context, ds, tt):
    """Mỗi hoạt động chỉ bấm xem 1 lần rồi nhớ lại. Lỗi thì thử lại sau 5 phút (tối đa 6 lần), mỗi lần quét làm tối đa 2 hoạt động."""
    ct, thu, sl = tt["chi_tiet"], tt["chi_tiet_thu"], tt["chi_tiet_so_lan"]
    so_lan = 0
    for hd in ds:
        if hd["id"] in ct or sl.get(hd["id"], 0) >= SO_LAN_LAY_CHI_TIET_TOI_DA:
            continue
        if time.time() - thu.get(hd["id"], 0) < 300:
            continue
        if so_lan >= 2:
            break
        so_lan += 1
        thu[hd["id"]] = time.time()
        sl[hd["id"]] = sl.get(hd["id"], 0) + 1
        try:
            ct[hd["id"]] = lay_chi_tiet_hoat_dong(context, hd["id"])
            log(f"Đã lấy thông tin ngắn ({len(ct[hd['id']])} dòng) cho: {hd['id'][:50]}")
        except Exception as e:
            log("Không lấy được thông tin ngắn:", type(e).__name__, str(e)[:80])


def dinh_dang_chi_tiet(dong):
    """Chỉ giữ lại đúng 2 dòng Thời gian tổ chức và Địa điểm."""
    ra = []
    for i, d in enumerate(dong or []):
        d = d.strip()
        if i == 0 and d.lower().startswith("thông tin về"):
            continue
        d = d.lstrip("-•*– ").strip()
        if not d:
            continue
        nhan, _, gia_tri = d.partition(":")
        kiem_tra = (nhan if gia_tri else d).lower()
        bt = next((b for tu_khoa, b in NHAN_CAN_LAY if any(k in kiem_tra for k in tu_khoa)), None)
        if not bt:
            continue
        if gia_tri:
            ra.append(f"{bt} <b>{html.escape(nhan)}:</b>{html.escape(gia_tri)}")
        else:
            ra.append(f"{bt} {html.escape(d)}")
    return "\n".join(ra)


def dinh_dang_thong_so_slot(hd):
    """Hiển thị rõ số slot đã đăng ký, tổng chỉ tiêu và số slot còn trống theo thời gian thực"""
    icon_cho = "🟢" if hd["con_cho"] > 0 else "🔴"
    if hd["da_dk"] is not None and hd["tong_slot"] is not None:
        return (
            f"Đã đăng ký: <b>{hd['da_dk']}/{hd['tong_slot']}</b> | "
            f"{icon_cho} Còn trống: <b>{hd['con_cho']}</b>"
        )
    return f"{icon_cho} Còn trống: <b>{hd['con_cho']}</b>"


def tao_bao_cao_dinh_ky(ds, chi_tiet=None, gio_gui=None, cap_nhat_luc=None):
    chi_tiet = chi_tiet or {}
    so_hd = len(ds)
    tong_cho = sum(h["con_cho"] for h in ds)
    icon_cho = "🟢" if tong_cho > 0 else "🔴"
    gio_vn = gio_gui or datetime.now(MUI_GIO_VN)
    dong_cap_nhat = f"\n🔄 Cập nhật lúc {cap_nhat_luc:%H:%M:%S}" if cap_nhat_luc else ""

    if so_hd == 0:
        mo_ta_ds = "<i>Hiện tại không có sự kiện nào trong danh sách.</i>"
    else:
        cac_muc = []
        for h in ds:
            dong_ct = dinh_dang_chi_tiet(chi_tiet.get(h["id"]))
            ct_thut_le = (
                "\n\n" + "\n".join(f"   {d}" for d in dong_ct.splitlines())
                if dong_ct else ""
            )
            cac_muc.append(
                f"- {html.escape(h['ten'])}\n"
                f"       {dinh_dang_thong_so_slot(h)}"
                f"{ct_thut_le}"
            )
        mo_ta_ds = "Danh sách hiện tại:\n" + "\n\n".join(cac_muc)

    return (
        f"Em mời anh Đức lụm slot drl ạ\n"
        f"📊 <b>IUH ĐRL — BÁO CÁO ĐỊNH KỲ</b> <i>(cuối ngày {BAO_CAO_LUC[0]:02d}:{BAO_CAO_LUC[1]:02d})</i>\n\n"
        f"⏰ {gio_vn:%H:%M • %d/%m/%Y}{dong_cap_nhat}\n\n"
        f"🟢 Bot hoạt động bình thường • Quét mỗi {CHU_KY_QUET}s\n\n"
        f"📋 <b>{so_hd} hoạt động</b> | {icon_cho} <b>Tổng còn trống: {tong_cho}</b>\n\n"
        f"{mo_ta_ds}\n\n"
        f"🔔 <i>Bot sẽ báo ngay khi có hoạt động mới hoặc xuất hiện slot trống.</i>"
    )


def tao_tin_hoat_dong(tieu_de, hd, chi_tiet=None, loai="slot", cap_nhat_luc=None):
    if loai == "slot" and hd["con_cho"] <= 0:
        tieu_de = "🔴 <b>Slot đã hết</b>"        # có người đăng ký mất slot: tin tự đổi sang đỏ
    chi_tiet_chu = dinh_dang_chi_tiet(chi_tiet)
    return (
        f"{tieu_de}\n"
        f"<b>{html.escape(hd['ten'])}</b>\n"
        f"{dinh_dang_thong_so_slot(hd)}\n"
        + (f"\n{chi_tiet_chu}\n" if chi_tiet_chu else "")
        + (f"\n🔄 <i>Cập nhật lúc {cap_nhat_luc:%H:%M:%S}</i>\n" if cap_nhat_luc else "")
        + f"\n<a href=\"{URL_DANH_SACH}\">Mở trang đăng ký</a>"
    )


# ---------------------------------------------------------------- Trạng thái
def doc_trang_thai():
    """Trả về (trạng thái, có_đọc_được_file). Hiểu cả định dạng file cũ."""
    tt = {"hoat_dong": {}, "lan_bao_cuoi": 0.0, "loi_tu": 0.0, "lan_bao_loi": 0.0,
          "chi_tiet": {}, "chi_tiet_thu": {}, "chi_tiet_so_lan": {}, "tin_song": {}}
    try:
        du_lieu = json.loads(FILE_TRANG_THAI.read_text(encoding="utf-8"))
    except Exception:
        return tt, False
    if not isinstance(du_lieu, dict):
        return tt, False
    if isinstance(du_lieu.get("hoat_dong"), dict):
        tt["hoat_dong"] = du_lieu["hoat_dong"]
        for k in ("chi_tiet", "chi_tiet_thu", "chi_tiet_so_lan", "tin_song"):
            if isinstance(du_lieu.get(k), dict):
                tt[k] = du_lieu[k]
        for k in ("lan_bao_cuoi", "loi_tu", "lan_bao_loi"):
            try:
                tt[k] = float(du_lieu.get(k) or 0)
            except (TypeError, ValueError):
                pass
    else:
        tt["hoat_dong"] = {k: v for k, v in du_lieu.items() if isinstance(v, (int, float)) and k != "lan_bao_cuoi"}
    return tt, True


def luu_trang_thai(tt):
    if len(tt["hoat_dong"]) > 300:
        tt["hoat_dong"] = dict(list(tt["hoat_dong"].items())[-300:])
    for k in ("chi_tiet", "chi_tiet_thu", "chi_tiet_so_lan", "tin_song"):
        if len(tt[k]) > 100:
            tt[k] = dict(list(tt[k].items())[-100:])
    tam = FILE_TRANG_THAI.with_suffix(".tmp")
    tam.write_text(json.dumps(tt, ensure_ascii=False), encoding="utf-8")
    tam.replace(FILE_TRANG_THAI)


def xu_ly_thay_doi(ds, tt, co_nen):
    """Báo hoạt động mới / slot vừa mở. co_nen=False nghĩa là chưa có file trạng thái (lần đầu hoặc bị mất):
    chỉ ghi nhớ làm mốc, không báo 'hoạt động mới' để khỏi spam."""
    cu = tt["hoat_dong"]
    for hd in ds:
        truoc = cu.get(hd["id"])
        if isinstance(truoc, dict):
            truoc = truoc.get("con_cho")
        tieu_de = loai = None
        if truoc is None:
            if co_nen:
                tieu_de, loai = "🆕 <b>Hoạt động mới</b>", "moi"
            elif hd["con_cho"] > 0:
                tieu_de, loai = "🟢 <b>Đang có slot trống</b>", "slot"
        elif truoc <= 0 < hd["con_cho"]:
            tieu_de, loai = "🟢 <b>Vừa có slot trống</b>", "slot"

        if tieu_de:
            bay_gio = time.time()
            noi_dung = tao_tin_hoat_dong(tieu_de, hd, tt["chi_tiet"].get(hd["id"]), loai=loai)
            mid = gui_tin_id(noi_dung)
            if mid is None:
                continue                   # gửi lỗi: giữ trạng thái cũ để lần quét sau báo lại
            if mid:
                theo_doi_tin(tt, hd["id"], mid, loai, tieu_de, noi_dung, bay_gio, hd["id"])
        cu[hd["id"]] = hd["con_cho"]


# ---------------------------------------------------------------- Tin nhắn tự cập nhật số liệu
def dau_vet(noi_dung):
    return hashlib.md5(noi_dung.encode("utf-8")).hexdigest()


def theo_doi_tin(tt, khoa, message_id, loai, tieu_de, noi_dung, thoi_diem, id_hd=None):
    """Nhớ tin vừa gửi để các lần quét sau sửa số liệu ngay trong tin đó. Tin mới thay thế tin cũ cùng khóa."""
    tt["tin_song"][khoa] = {
        "mid": message_id, "loai": loai, "tieu_de": tieu_de, "id": id_hd,
        "t": thoi_diem, "sig": dau_vet(noi_dung),
    }


def dung_lai_tin(m, ds, tt, cap_nhat_luc=None):
    """Dựng lại nội dung tin theo số liệu mới nhất. Trả về None nếu không còn dữ liệu để dựng."""
    if m["loai"] == "bao_cao":
        return tao_bao_cao_dinh_ky(ds, tt["chi_tiet"], gio_gui=datetime.fromtimestamp(m["t"], MUI_GIO_VN),
                                   cap_nhat_luc=cap_nhat_luc)
    hd = next((h for h in ds if h["id"] == m.get("id")), None)
    if hd is None:
        return None
    return tao_tin_hoat_dong(m["tieu_de"], hd, tt["chi_tiet"].get(hd["id"]), loai=m["loai"], cap_nhat_luc=cap_nhat_luc)


def cap_nhat_tin_song(ds, tt):
    """Số liệu đổi (ví dụ 249/250 -> 250/250) thì sửa thẳng vào tin đã gửi, không gửi tin mới."""
    bay_gio = time.time()
    for khoa, m in list(tt["tin_song"].items()):
        try:
            if bay_gio - m["t"] > THOI_GIAN_CAP_NHAT_TIN:
                del tt["tin_song"][khoa]
                continue
            hien_tai = dung_lai_tin(m, ds, tt)
            if hien_tai is None or dau_vet(hien_tai) == m["sig"]:
                continue
            ket_qua = sua_tin(m["mid"], dung_lai_tin(m, ds, tt, datetime.now(MUI_GIO_VN)))
            if ket_qua == "ok":
                m["sig"] = dau_vet(hien_tai)
                log(f"Đã cập nhật số liệu trong tin: {khoa[:40]}")
            elif ket_qua == "gone":
                del tt["tin_song"][khoa]
        except Exception as e:
            log("Lỗi khi cập nhật tin:", type(e).__name__, str(e)[:80])


def moc_bao_cao_gan_nhat():
    """Mốc báo cáo (23:59 giờ VN) gần nhất đã qua."""
    bay_gio = datetime.now(MUI_GIO_VN)
    moc = bay_gio.replace(hour=BAO_CAO_LUC[0], minute=BAO_CAO_LUC[1], second=0, microsecond=0)
    if moc > bay_gio:
        moc -= timedelta(days=1)
    return moc


def giay_den_moc_tiep():
    """Số giây còn lại tới mốc báo cáo kế tiếp."""
    moc_tiep = moc_bao_cao_gan_nhat() + timedelta(days=1)
    return (moc_tiep - datetime.now(MUI_GIO_VN)).total_seconds()


def can_bao_cao(tt):
    """Mỗi ngày báo cáo 1 lần vào 23:59. Mốc nào chưa báo thì báo ở lần quét đầu tiên sau mốc đó (trễ quá 3 tiếng thì bỏ)."""
    moc = moc_bao_cao_gan_nhat()
    tre = datetime.now(MUI_GIO_VN).timestamp() - moc.timestamp()
    if tre > BAO_CAO_TRE_TOI_DA:
        return False
    if tt["lan_bao_cuoi"] > 0:
        return tt["lan_bao_cuoi"] < moc.timestamp()
    return tre < 600     # chưa có mốc (file trạng thái mất hoặc chạy lần đầu): chỉ báo nếu đang đúng giờ


def ghi_nhan_loi(tt, co_tt, noi_dung, ngay_lap_tuc=False):
    """Chỉ báo Telegram khi lỗi kéo dài, và chỉ 1 lần (3 tiếng nhắc lại), không báo mỗi lần lỗi."""
    bay_gio = time.time()
    if not tt["loi_tu"]:
        tt["loi_tu"] = bay_gio
    nguong = NGUONG_BAO_LOI if co_tt else 0
    if (ngay_lap_tuc or bay_gio - tt["loi_tu"] >= nguong) and bay_gio - tt["lan_bao_loi"] >= NHAC_LAI_LOI:
        if gui_tin(f"⚠️ <b>Lỗi Bot ĐRL:</b> {html.escape(noi_dung)}"):
            tt["lan_bao_loi"] = bay_gio


def ghi_nhan_het_loi(tt):
    if tt["loi_tu"]:
        if tt["lan_bao_loi"]:
            phut = int((time.time() - tt["loi_tu"]) / 60)
            gui_tin(f"✅ Bot ĐRL đã hoạt động lại (gián đoạn khoảng {phut} phút).")
        tt["loi_tu"] = 0.0
        tt["lan_bao_loi"] = 0.0


# ---------------------------------------------------------------- Chương trình chính
def main():
    han_chot = time.time() + THOI_GIAN_CHAY
    tt, co_tt = doc_trang_thai()
    co_nen = co_tt
    NGAN_SACH["dang_nhap"] = SO_LAN_DANG_NHAP
    loi_lien_tiep = 0
    context = page = None
    log(f"Bắt đầu phiên chạy. Trạng thái cũ: {'có' if co_tt else 'không có'}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            while time.time() < han_chot:
                try:
                    if page is None:
                        context, page, noi_dung = mo_phien(browser)
                    else:
                        noi_dung = tai_trang_danh_sach(page)
                        if not da_dang_nhap(noi_dung):
                            log("Phiên đã hết hạn, đăng nhập lại")
                            dong_context(context)
                            context = page = None
                            xoa_phien_da_luu()
                            continue

                    ds = phan_tich_bang(noi_dung)
                    loi_lien_tiep = 0
                    ghi_nhan_het_loi(tt)
                    cap_nhat_chi_tiet(context, [h for h in ds if h["id"] not in tt["hoat_dong"]], tt)
                    xu_ly_thay_doi(ds, tt, co_nen)
                    co_nen = True
                    cap_nhat_chi_tiet(context, ds, tt)
                    if can_bao_cao(tt):
                        bay_gio = time.time()
                        noi_dung_bc = tao_bao_cao_dinh_ky(ds, tt["chi_tiet"],
                                                          gio_gui=datetime.fromtimestamp(bay_gio, MUI_GIO_VN))
                        mid_bc = gui_tin_id(noi_dung_bc, im_lang=True)
                        if mid_bc is not None:
                            tt["lan_bao_cuoi"] = bay_gio
                            if mid_bc:
                                theo_doi_tin(tt, KHOA_BAO_CAO, mid_bc, "bao_cao", "", noi_dung_bc, bay_gio)
                    cap_nhat_tin_song(ds, tt)
                    luu_trang_thai(tt)
                    log(f"Quét xong: {len(ds)} hoạt động, còn chỗ: {sum(h['con_cho'] for h in ds)}")
                    cho = max(5, CHU_KY_QUET + random.uniform(-3, 3))
                    den_moc = giay_den_moc_tiep()
                    if den_moc < cho:                      # sắp tới giờ tròn: ngủ vừa đủ để quét ngay sau mốc
                        cho = den_moc + 1
                    elif 0 < den_moc - (han_chot - time.time()) <= 90:
                        han_chot = time.time() + den_moc + 30   # mốc giờ ngay sau khi hết phiên: kéo dài phiên để kịp báo
                    time.sleep(cho)

                except SaiTaiKhoan as e:
                    log(str(e))
                    ghi_nhan_loi(tt, co_tt, str(e), ngay_lap_tuc=True)
                    break
                except DangNhapThatBai as e:
                    log(str(e))
                    ghi_nhan_loi(tt, co_tt, str(e))
                    break
                except Exception as e:
                    loi_lien_tiep += 1
                    log(f"Lỗi khi quét ({loi_lien_tiep}): {type(e).__name__}: {str(e)[:100]}")
                    if loi_lien_tiep >= 2 and page is not None:
                        dong_context(context)           # làm mới trình duyệt, dùng lại cookie đã lưu
                        context = page = None
                    if loi_lien_tiep >= 3:
                        ghi_nhan_loi(tt, co_tt, f"{type(e).__name__}: {str(e)[:100]}")
                    time.sleep(min(15 * 2 ** min(loi_lien_tiep, 4), 120))
        finally:
            try:
                if context is not None:
                    luu_phien(context)
            except Exception:
                pass
            try:
                luu_trang_thai(tt)
            except Exception as e:
                log("Không lưu được trạng thái:", type(e).__name__)
            try:
                browser.close()
            except Exception:
                pass
    log("Kết thúc phiên chạy")


if __name__ == "__main__":
    main()