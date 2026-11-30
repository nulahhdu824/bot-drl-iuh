import html
import json
import random
import re
import time
from datetime import datetime
from pathlib import Path
import requests
from bs4 import BeautifulSoup

# ================= 1. ĐIỀN THÔNG TIN CỦA BẠN =================
BOT_TOKEN = "9000418033:AAEY79absnMrvW7XvCUKTVTTLM2wixz-q0c"
CHAT_ID = "5883664917"
COOKIE = "PHPSESSID=pk9cesgfmjbs09jgfdk15bu3es"



# =============================================================

URL_DANH_SACH = "https://doantn.iuh.edu.vn/doanvien.html@211@Tra-cuu"
CHU_KY_QUET = 30          # Quét mỗi 30 giây
CHU_KY_BAO_CAO = 3600     # Gửi báo cáo định kỳ mỗi 1 tiếng (3600s)
FILE_TRANG_THAI = Path(__file__).with_name("trang_thai.json")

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
        raise RuntimeError("Cookie hết hạn! Cần đăng nhập lại web trường để lấy PHPSESSID mới.")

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
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": noi_dung,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        return r.ok
    except Exception:
        return False

def tao_bao_cao_dinh_ky(ds):
    so_hd = len(ds)
    tong_cho = sum(h["con_cho"] for h in ds)
    icon_cho = "🟢" if tong_cho > 0 else "🔴"

    if so_hd == 0:
        mo_ta_ds = "<i>Hiện tại không có sự kiện nào trong danh sách.</i>"
    else:
        danh_sach_chu = "\n".join(
            f"• {html.escape(h['ten'])} — <b>Còn: {h['con_cho']}</b>" for h in ds
        )
        mo_ta_ds = f"<i>Danh sách hiện tại:</i>\n{danh_sach_chu}"

    return (
        f"📊 <b>IUH ĐRL — BÁO CÁO ĐỊNH KỲ</b> <i>(1 tiếng / lần)</i>\n\n"
        f"⏰ {datetime.now():%H:%M • %d/%m/%Y}\n\n"
        f"🟢 Bot hoạt động bình thường • Quét mỗi {CHU_KY_QUET}s\n\n"
        f"📋 <b>{so_hd} hoạt động</b> | {icon_cho} <b>Còn chỗ: {tong_cho}</b>\n\n"
        f"{mo_ta_ds}\n\n"
        f"🔔 <i>Bot sẽ báo ngay khi có hoạt động mới hoặc xuất hiện slot trống.</i>\n"
    )

def main():
    try:
        trang_thai = json.loads(FILE_TRANG_THAI.read_text(encoding="utf-8"))
    except Exception:
        trang_thai = {}

    lan_bao_cao = 0
    so_loi = 0
    print("✅ Bot đã khởi động! Nhấn Ctrl+C để tắt.")

    while True:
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
                        f"👉 <a href='{URL_DANH_SACH}'>Bấm vào đây để đăng ký ngay</a>\n"
                        f"────────────────────\n"
                        f"☕ Ủng hộ : <a href='{LINK_DONATE}'>Donate</a>"
                    )
                    if not gui_tin(tin) and truoc is not None:
                        moi[hd["id"]] = truoc
                        continue
                moi[hd["id"]] = hd["con_cho"]

            trang_thai = moi
            FILE_TRANG_THAI.write_text(json.dumps(trang_thai, ensure_ascii=False, indent=2), encoding="utf-8")

            if time.time() - lan_bao_cao >= CHU_KY_BAO_CAO:
                if gui_tin(tao_bao_cao_dinh_ky(ds)):
                    lan_bao_cao = time.time()
            so_loi = 0
        except Exception as e:
            so_loi += 1
            print("❌ Lỗi:", e)
            if so_loi == 3:
                gui_tin("⚠️ <b>Cảnh báo:</b> Bot lỗi 3 lần liên tiếp. Kiểm tra lại Cookie PHPSESSID!")

        time.sleep(min(CHU_KY_QUET * (1 + so_loi), 600) + random.uniform(0, 5))

if __name__ == "__main__":
    main()