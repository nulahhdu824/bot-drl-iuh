import html
import json
import random
import re
import time
from datetime import datetime
from pathlib import Path
import requests
from bs4 import BeautifulSoup

# ================= ĐIỀN THÔNG TIN CỦA BẠN =================
BOT_TOKEN = "9000418033:AAEY79absnMrvW7XvCUKTVTTLM2wixz-q0c"
CHAT_ID = "5883664917"
COOKIE = "PHPSESSID=2a3knkb0afaj3gkk9alfi1sfmo"
# ============================================================

URL_DANH_SACH = "https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu"
CHU_KY_QUET = 20          # Quét mỗi 20 giây (siêu nhanh!)
THOI_GIAN_CHAY = 330      # Chạy liên tục 5.5 phút (330 giây) mỗi phiên rồi lưu trạng thái
FILE_TRANG_THAI = Path("trang_thai.json")

def lay_hoat_dong():
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/158.0.0.0",
        "Referer": "https://doantn.iuh.edu.vn/login.html",
        "Cookie": COOKIE,
    }
    r = requests.get(URL_DANH_SACH, headers=headers, timeout=20)
    r.raise_for_status()
    r.encoding = "utf-8"

    if "Hoạt động(T/gia)" not in r.text:
        raise RuntimeError("Cookie PHPSESSID đã hết hạn!")

    soup = BeautifulSoup(r.text, "html.parser")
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

            hd_id = re.sub(r"\(\d+\s*/\s*\d+\)", "", ten_hd).strip()
            ket_qua.append({
                "id": hd_id,
                "ten": f"{ten_hd} ({diem}đ - Hạn: {han_dk})",
                "con_cho": con_cho,
            })
    return ket_qua

def gui_tin(noi_dung):
    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": noi_dung, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception:
        pass

def main():
    try:
        trang_thai = json.loads(FILE_TRANG_THAI.read_text(encoding="utf-8"))
    except Exception:
        trang_thai = {}

    bat_dau = time.time()
    da_bao_cao_gio = False

    while time.time() - bat_dau < THOI_GIAN_CHAY:
        try:
            ds = lay_hoat_dong()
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
            FILE_TRANG_THAI.write_text(json.dumps(trang_thai, ensure_ascii=False, indent=2), encoding="utf-8")

            # Gửi báo cáo định kỳ mỗi đầu tiếng (phút 00-05)
            if datetime.now().minute < 5 and not da_bao_cao_gio:
                tong_cho = sum(h["con_cho"] for h in ds)
                icon_cho = "🟢" if tong_cho > 0 else "🔴"
                gui_tin(
                    f"📊 <b>IUH ĐRL — BÁO CÁO ĐỊNH KỲ</b>\n\n"
                    f"🟢 Bot chạy 24/7 trên Cloud • Quét mỗi {CHU_KY_QUET}s\n\n"
                    f"📋 <b>{len(ds)} hoạt động</b> | {icon_cho} <b>Còn chỗ: {tong_cho}</b>"
                )
                da_bao_cao_gio = True

        except Exception as e:
            gui_tin(f"⚠️ <b>Lỗi Bot ĐRL:</b> {e}")
            break  # Dừng phiên nếu cookie hết hạn để tránh spam cảnh báo

        time.sleep(CHU_KY_QUET + random.uniform(0, 3))

if __name__ == "__main__":
    main()
