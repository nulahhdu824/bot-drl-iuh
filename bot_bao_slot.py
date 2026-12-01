import html
import json
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import cloudscraper
import ddddocr
import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ================= CẤU HÌNH TỰ ĐỘNG =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = "5883664917"
IUH_USER = os.environ.get("IUH_USER", "")
IUH_PASS = os.environ.get("IUH_PASS", "")
# ====================================================

URL_BASE = "http://doantn.iuh.edu.vn"
URL_LOGIN = f"{URL_BASE}/login.html"
URL_CAPTCHA = f"{URL_BASE}/components/com_contact/captcha.php"
URL_DANH_SACH = f"{URL_BASE}/doanvien.html@211@Tra-cuu"

CHU_KY_QUET = 15          # Quét mỗi 15 giây
THOI_GIAN_CHAY = 450      # Chạy 7 phút 30 giây mỗi phiên (khớp lịch 10 phút)
FILE_TRANG_THAI = Path("trang_thai.json")
MUI_GIO_VN = timezone(timedelta(hours=7))

ocr = ddddocr.DdddOcr(show_ad=False)


def gui_tin(noi_dung):
    if not BOT_TOKEN:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": noi_dung, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception:
        pass


def tao_session():
    s = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "mobile": False}
    )
    s.verify = False
    s.max_redirects = 10
    s.headers.update({
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": URL_LOGIN,
    })
    return s


def dang_nhap_tu_dong(session):
    """Tự động tải trang login qua HTTP, giải Captcha và đăng nhập"""
    if not IUH_USER or not IUH_PASS:
        raise RuntimeError("Thiếu IUH_USER hoặc IUH_PASS trong GitHub Secrets!")

    ocr.set_ranges(6)
    ly_do_cuoi = "Không rõ phản hồi từ máy chủ"

    for _ in range(15):
        try:
            session.cookies.clear()
            login_page = session.get(URL_LOGIN, timeout=20, verify=False)
            login_page.encoding = "utf-8"

            soup = BeautifulSoup(login_page.text, "html.parser")
            form = soup.find("form", {"id": "frmLogin"})
            if not form:
                ly_do_cuoi = f"Không thấy form login (HTTP {login_page.status_code}, URL: {login_page.url})"
                time.sleep(1.5)
                continue

            payload = {
                inp.get("name"): inp.get("value", "")
                for inp in form.find_all("input")
                if inp.get("name")
            }

            img_res = session.get(URL_CAPTCHA, timeout=20, verify=False)
            ma_captcha = re.sub(r"[^a-zA-Z0-9]", "", ocr.classification(img_res.content).strip())[:5]
            if len(ma_captcha) != 5:
                ly_do_cuoi = f"OCR đọc thiếu ký tự: '{ma_captcha}'"
                continue

            payload.update({
                "mssv": IUH_USER,
                "password": IUH_PASS,
                "security_code": ma_captcha,
                "btLogin": "Đăng nhập",
            })
            res_post = session.post(URL_LOGIN, data=payload, timeout=20, verify=False)
            res_post.encoding = "utf-8"

            check = session.get(URL_DANH_SACH, timeout=20, verify=False)
            check.encoding = "utf-8"
            if "Hoạt động(T/gia)" in check.text:
                return session.cookies.get("PHPSESSID", "")

            soup_err = BeautifulSoup(res_post.text, "html.parser")
            alert = soup_err.find(class_=re.compile(r"alert|error|danger|warning|msg", re.I))
            if alert and alert.get_text(strip=True):
                ly_do_cuoi = f"Web báo: {alert.get_text(strip=True)} (Captcha: {ma_captcha})"
            else:
                ly_do_cuoi = f"Sai MSSV/mật khẩu hoặc Captcha ({ma_captcha})"
        except Exception as e:
            ly_do_cuoi = f"Lỗi kết nối: {str(e)[:120]}"
        time.sleep(1.5)

    raise RuntimeError(f"Đăng nhập thất bại sau 15 lần! Chi tiết: {ly_do_cuoi}")


def lay_hoat_dong(session):
    try:
        r = session.get(URL_DANH_SACH, timeout=20, verify=False)
        r.encoding = "utf-8"
        text_html = r.text
    except Exception:
        text_html = ""

    if "Hoạt động(T/gia)" not in text_html:
        phpsessid_moi = dang_nhap_tu_dong(session)
        r = session.get(URL_DANH_SACH, timeout=20, verify=False)
        r.encoding = "utf-8"
        if "Hoạt động(T/gia)" not in r.text:
            raise RuntimeError("Cookie hết hạn và tự đăng nhập lại thất bại!")
        return phan_tich_bang(r.text), phpsessid_moi

    return phan_tich_bang(text_html), session.cookies.get("PHPSESSID", "")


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
            con_cho = 0
            match = re.search(r"\((\d+)\s*/\s*(\d+)\)", ten_hd)
            if match:
                con_cho = max(int(match.group(2)) - int(match.group(1)), 0)
            elif "đã đủ số lượng" not in trang_thai.lower():
                con_cho = 1

            hd_id = re.sub(r"\(\d+\s*/\s*(\d+)\)", "", ten_hd).strip()
            ket_qua.append({
                "id": hd_id,
                "ten": f"{ten_hd} ({diem}đ - Hạn: {han_dk})",
                "con_cho": con_cho,
            })
    return ket_qua


def tao_bao_cao_dinh_ky(ds):
    so_hd = len(ds)
    tong_cho = sum(h["con_cho"] for h in ds)
    icon_cho = "🟢" if tong_cho > 0 else "🔴"
    gio_vn = datetime.now(MUI_GIO_VN)

    if so_hd == 0:
        mo_ta_ds = "<i>Hiện tại không có sự kiện nào trong danh sách.</i>"
    else:
        danh_sach_chu = "\n".join(
            f"• {html.escape(h['ten'])} — <b>Còn: {h['con_cho']}</b>" for h in ds
        )
        mo_ta_ds = f"<i>Danh sách hiện tại:</i>\n{danh_sach_chu}"

    return (
        f"Em mời anh Đức lụm slot drl ạ\n"
        f"📊 <b>IUH ĐRL — BÁO CÁO ĐỊNH KỲ</b> <i>(1 tiếng / lần)</i>\n\n"
        f"⏰ {gio_vn:%H:%M • %d/%m/%Y}\n\n"
        f"🟢 Bot hoạt động bình thường • Quét mỗi {CHU_KY_QUET}s\n\n"
        f"📋 <b>{so_hd} hoạt động</b> | {icon_cho} <b>Còn chỗ: {tong_cho}</b>\n\n"
        f"{mo_ta_ds}\n\n"
        f"🔔 <i>Bot sẽ báo ngay khi có hoạt động mới hoặc xuất hiện slot trống.</i>"
    )


def main():
    try:
        du_lieu = json.loads(FILE_TRANG_THAI.read_text(encoding="utf-8"))
        if "hoat_dong" in du_lieu:
            trang_thai = du_lieu["hoat_dong"]
            saved_cookie = du_lieu.get("phpsessid", "")
        else:
            trang_thai = du_lieu
            saved_cookie = ""
    except Exception:
        trang_thai = {}
        saved_cookie = ""

    session = tao_session()
    if saved_cookie:
        session.cookies.set("PHPSESSID", saved_cookie, domain="doantn.iuh.edu.vn")

    bat_dau = time.time()
    da_bao_cao_gio = False

    while time.time() - bat_dau < THOI_GIAN_CHAY:
        try:
            ds, current_cookie = lay_hoat_dong(session)
            moi = {}
            for hd in ds:
                truoc = trang_thai.get(hd["id"])
                tieu_de = None
                if truoc is None:
                    tieu_de = "🆕 <b>IUH ĐRL — HOẠT ĐỘNG MỚI</b>"
                elif truoc <= 0 < hd["con_cho"]:
                    tieu_de = "🟢 <b>IUH ĐRL — VỪA CÓ SLOT TRỐNG</b>"

                if tieu_de:
                    icon_cho = "🟢" if hd["con_cho"] > 0 else "🔴"
                    tin = (
                        f"{tieu_de}\n\n"
                        f"📌 {html.escape(hd['ten'])}\n\n"
                        f"{icon_cho} <b>Còn chỗ: {hd['con_cho']}</b>\n\n"
                        f"👉 <a href='{URL_DANH_SACH}'>Bấm vào đây để đăng ký ngay</a>"
                    )
                    gui_tin(tin)
                moi[hd["id"]] = hd["con_cho"]

            trang_thai = moi
            luu_tru = {"phpsessid": current_cookie, "hoat_dong": trang_thai}
            FILE_TRANG_THAI.write_text(json.dumps(luu_tru, ensure_ascii=False, indent=2), encoding="utf-8")

            if datetime.now(MUI_GIO_VN).minute < 50 and not da_bao_cao_gio:
                gui_tin(tao_bao_cao_dinh_ky(ds))
                da_bao_cao_gio = True

        except Exception as e:
            gui_tin(f"⚠️ <b>Lỗi Bot ĐRL:</b> {e}")
            break

        time.sleep(CHU_KY_QUET + random.uniform(0, 3))


if __name__ == "__main__":
    main()
