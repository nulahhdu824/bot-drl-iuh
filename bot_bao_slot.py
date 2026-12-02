import base64
import html
import json
import os
import random
import re
import time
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

CHU_KY_QUET = 12          # Quét nhanh mỗi 12 giây
THOI_GIAN_CHAY = 575      # Trực 9 phút 35 giây mỗi phiên (khớp lịch 10 phút)
BAO_CAO_MOI_GIO = 1       # Gửi báo cáo định kỳ mỗi 1 tiếng
FILE_TRANG_THAI = Path("trang_thai.json")
FILE_COOKIE = Path("cookies.json")
MUI_GIO_VN = timezone(timedelta(hours=7))

ocr = ddddocr.DdddOcr(show_ad=False)


def gui_tin(noi_dung):
    """Gửi tin nhắn Telegram và trả về True nếu gửi thành công"""
    if not BOT_TOKEN:
        return False
    for _ in range(2):
        try:
            res = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={"chat_id": CHAT_ID, "text": noi_dung, "parse_mode": "HTML", "disable_web_page_preview": True},
                timeout=10,
            )
            if res.status_code == 200:
                return True
        except Exception:
            time.sleep(1)
    return False


def lay_html_an_toan(page):
    """Đợi trang ngừng điều hướng rồi mới lấy HTML để tránh lỗi Page.content"""
    for _ in range(5):
        try:
            page.wait_for_load_state("load", timeout=10000)
            return page.content()
        except Exception:
            time.sleep(0.5)
    return ""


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


def trich_xuat_anh_captcha(page):
    """Lấy ảnh trực tiếp từ thẻ img trên trình duyệt bằng Canvas"""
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
    if not data_url or "," not in data_url:
        return b""
    return base64.b64decode(data_url.split(",", 1)[1])


def dang_nhap_sach(browser):
    """Tạo Context sạch và thử tối đa 25 lần đọc Captcha siêu tốc"""
    if not IUH_USER or not IUH_PASS:
        raise RuntimeError("Thiếu IUH_USER hoặc IUH_PASS trong GitHub Secrets!")

    ly_do_cuoi = "Không tải được trang đăng nhập"

    for lan in range(1, 26):
        context = browser.new_context(
            ignore_https_errors=True,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        page = context.new_page()
        try:
            page.goto(URL_LOGIN, wait_until="load", timeout=25000)
            page.wait_for_selector("#frmLogin", timeout=10000)
            page.wait_for_function(
                "() => { const img = document.querySelector(\"img[src*='captcha']\"); return img && img.complete && img.naturalWidth > 10; }",
                timeout=10000,
            )
            time.sleep(0.5)

            raw_bytes = trich_xuat_anh_captcha(page)
            if not raw_bytes:
                ly_do_cuoi = "Tường lửa trường tạm ẩn ảnh Captcha"
                context.close()
                time.sleep(2.5)
                continue

            clean_png = xu_ly_anh_captcha(raw_bytes)
            raw_text = ocr.classification(clean_png).strip()
            ma_captcha = re.sub(r"[^a-zA-Z0-9]", "", raw_text)[:5]
            if len(ma_captcha) != 5:
                ly_do_cuoi = f"OCR đọc chưa đủ 5 ký tự: '{raw_text}'"
                context.close()
                time.sleep(1.5)
                continue

            page.fill("input[name='mssv']", IUH_USER)
            page.fill("input[name='password']", IUH_PASS)
            page.fill("input[name='security_code']", ma_captcha)
            page.click("input[name='btLogin'], button[name='btLogin']")
            page.wait_for_load_state("load", timeout=15000)
            time.sleep(1.2)

            page.goto(URL_DANH_SACH, wait_until="load", timeout=25000)
            noi_dung = lay_html_an_toan(page)
            if "Hoạt động(T/gia)" in noi_dung:
                FILE_COOKIE.write_text(json.dumps(context.cookies()), encoding="utf-8")
                return context, page, noi_dung

            soup_err = BeautifulSoup(noi_dung, "html.parser")
            alert = soup_err.find(class_=re.compile(r"alert|error|danger|warning|msg", re.I))
            if alert and alert.get_text(strip=True):
                ly_do_cuoi = f"Web báo: {alert.get_text(strip=True)}"
            else:
                ly_do_cuoi = f"Sai Captcha ({ma_captcha}) ở lần {lan}"
        except Exception as e:
            ly_do_cuoi = f"Lỗi mạng: {str(e)[:100]}"

        context.close()
        time.sleep(2)

    raise RuntimeError(f"Đăng nhập thất bại sau 25 phiên sạch! Chi tiết: {ly_do_cuoi}")


def phan_tich_bang(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    target_table = next((t for t in soup.find_all("table") if "Hoạt động(T/gia)" in t.get_text()), None)
    if not target_table:
        return []

    ket_qua = []
    for row in target_table.find_all("tr")[1:]:
        cols = [col.get_text(strip=True) for col in row.find_all(["td", "th"])]
        if len(cols) >= 6:
            stt, ten_hd, hoc_ky, diem, han_dk, trang_thai = cols[:6]
            da_dk = None
            tong_slot = None
            con_cho = 0

            match = re.search(r"\((\d+)\s*/\s*(\d+)\)", ten_hd)
            if match:
                da_dk = int(match.group(1))
                tong_slot = int(match.group(2))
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


def dinh_dang_thong_so_slot(hd):
    """Hiển thị rõ số slot đã đăng ký, tổng chỉ tiêu và số slot còn trống theo thời gian thực"""
    icon_cho = "🟢" if hd["con_cho"] > 0 else "🔴"
    if hd["da_dk"] is not None and hd["tong_slot"] is not None:
        return (
            f"Đã đăng ký: <b>{hd['da_dk']}/{hd['tong_slot']}</b> | "
            f"{icon_cho} Còn trống: <b>{hd['con_cho']}</b>"
        )
    return f"{icon_cho} Còn trống: <b>{hd['con_cho']}</b>"


def tao_bao_cao_dinh_ky(ds):
    so_hd = len(ds)
    tong_cho = sum(h["con_cho"] for h in ds)
    icon_cho = "🟢" if tong_cho > 0 else "🔴"
    gio_vn = datetime.now(MUI_GIO_VN)

    if so_hd == 0:
        mo_ta_ds = "<i>Hiện tại không có sự kiện nào trong danh sách.</i>"
    else:
        danh_sach_chu = "\n".join(
            f"• {html.escape(h['ten'])}\n   └ {dinh_dang_thong_so_slot(h)}" for h in ds
        )
        mo_ta_ds = f"<i>Danh sách hiện tại:</i>\n{danh_sach_chu}"

    return (
        f"Em mời anh Đức lụm slot drl ạ\n"
        f"📊 <b>IUH ĐRL — BÁO CÁO ĐỊNH KỲ</b> <i>({BAO_CAO_MOI_GIO} tiếng / lần)</i>\n\n"
        f"⏰ {gio_vn:%H:%M • %d/%m/%Y}\n\n"
        f"🟢 Bot hoạt động bình thường • Quét mỗi {CHU_KY_QUET}s\n\n"
        f"📋 <b>{so_hd} hoạt động</b> | {icon_cho} <b>Tổng còn trống: {tong_cho}</b>\n\n"
        f"{mo_ta_ds}\n\n"
        f"🔔 <i>Bot sẽ báo ngay khi có hoạt động mới hoặc xuất hiện slot trống.</i>"
    )


def main():
    try:
        du_lieu = json.loads(FILE_TRANG_THAI.read_text(encoding="utf-8"))
        trang_thai = du_lieu.get("hoat_dong", du_lieu) if isinstance(du_lieu, dict) else {}
        lan_bao_cuoi = float(du_lieu.get("lan_bao_cuoi", 0)) if isinstance(du_lieu, dict) else 0.0
    except Exception:
        trang_thai = {}
        lan_bao_cuoi = 0.0

    bat_dau = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            ignore_https_errors=True,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        if FILE_COOKIE.exists():
            try:
                context.add_cookies(json.loads(FILE_COOKIE.read_text(encoding="utf-8")))
            except Exception:
                pass
        page = context.new_page()

        try:
            while time.time() - bat_dau < THOI_GIAN_CHAY:
                try:
                    page.goto(URL_DANH_SACH, wait_until="load", timeout=25000)
                    noi_dung = lay_html_an_toan(page)
                except Exception:
                    time.sleep(2)
                    continue

                if "Hoạt động(T/gia)" not in noi_dung:
                    context.close()
                    context, page, noi_dung = dang_nhap_sach(browser)

                ds = phan_tich_bang(noi_dung)
                moi = {}
                for hd in ds:
                    truoc = trang_thai.get(hd["id"])
                    tieu_de = None
                    if truoc is None:
                        tieu_de = "🆕 <b>IUH ĐRL — HOẠT ĐỘNG MỚI</b>"
                    elif truoc <= 0 < hd["con_cho"]:
                        tieu_de = "🟢 <b>IUH ĐRL — VỪA CÓ SLOT TRỐNG</b>"
                    elif hd["con_cho"] - truoc >= 3:
                        tieu_de = "🔥 <b>IUH ĐRL — VỪA NỚI THÊM SLOT</b>"

                    if tieu_de:
                        tin = (
                            f"{tieu_de}\n\n"
                            f"📌 {html.escape(hd['ten'])}\n\n"
                            f"📊 {dinh_dang_thong_so_slot(hd)}\n\n"
                            f"👉 <a href='{URL_DANH_SACH}'>Bấm vào đây để đăng ký ngay</a>"
                        )
                        if gui_tin(tin):
                            moi[hd["id"]] = hd["con_cho"]
                        else:
                            if truoc is not None:
                                moi[hd["id"]] = truoc
                    else:
                        moi[hd["id"]] = hd["con_cho"]

                trang_thai = moi

                hien_tai = time.time()
                if hien_tai - lan_bao_cuoi >= BAO_CAO_MOI_GIO * 3600:
                    if gui_tin(tao_bao_cao_dinh_ky(ds)):
                        lan_bao_cuoi = hien_tai

                FILE_TRANG_THAI.write_text(
                    json.dumps(
                        {"hoat_dong": trang_thai, "lan_bao_cuoi": lan_bao_cuoi},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )

                time.sleep(CHU_KY_QUET + random.uniform(0, 2))
        except Exception as e:
            gui_tin(f"⚠️ <b>Lỗi Bot ĐRL:</b> {e}")
        finally:
            try:
                context.close()
            except Exception:
                pass
            browser.close()


if __name__ == "__main__":
    main()