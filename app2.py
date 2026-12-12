import os
import io
import re
import requests
import streamlit as st
from datetime import datetime
from zoneinfo import ZoneInfo

from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate, PageTemplate, Frame, NextPageTemplate,
    Paragraph, Spacer, Table, TableStyle, PageBreak
)
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# ==========================================
# ページ基本設定
# ==========================================
st.set_page_config(page_title="製本仕様書・作業履歴 PDF生成", layout="wide")
st.title("📘 製本仕様書・製本作業履歴 PDF生成ツール")

# ==========================================
# 🔐 認証チェック（URLパラメータからのアクセスの場合は自動バイパス）
# ==========================================
query_params = st.query_params
url_order_no = query_params.get("ord", "")

if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if url_order_no:
    st.session_state.authenticated = True

if not st.session_state.authenticated:
    st.subheader("🔒 ログイン認証が必要です")
    correct_password = st.secrets.get("APP_PASSWORD", "gbook")
    entered_password = st.text_input("パスワードを入力してください", type="password")
    if st.button("ログイン", type="primary"):
        if entered_password == correct_password:
            st.session_state.authenticated = True
            st.success("✨ ログインに成功しました！")
            st.rerun()
        else:
            st.error("❌ パスワードが間違っています。")
    st.stop()

# ==========================================
# @pocket 接続設定 (Streamlit Secretsから読み込み)
# ==========================================
try:
    POCKET_API_KEY = st.secrets["POCKET_API_KEY"]
    st.sidebar.success("🔑 APIキー読込完了")
except Exception:
    POCKET_API_KEY = ""
    st.sidebar.error("⚠️ Secretsに `POCKET_API_KEY` が設定されていません。")

POCKET_BASE_URL = "https://app070.at-pocket.com/arkf05_bb"
APP_ID = 48

if st.sidebar.button("🚪 ログアウト"):
    st.session_state.authenticated = False
    st.rerun()


# ==========================================
# ユーティリティ関数
# ==========================================
def val_str(v):
    if v is None:
        return ""
    if isinstance(v, list):
        return ", ".join([str(x) for x in v if x is not None and str(x) != ""])
    if isinstance(v, dict):
        return str(v.get("value", v.get("label", "")))
    return str(v).strip()


def fmt_int_comma(v):
    s = val_str(v)
    if not s:
        return ""
    zen_to_han = str.maketrans("０１２３４５６７８９，．－＋", "0123456789,.-+")
    cleaned = s.translate(zen_to_han).replace(",", "").strip()
    if re.fullmatch(r"[+-]?\d+", cleaned):
        return f"{int(cleaned):,}"
    return s


def fmt_date_ymd(v):
    s = val_str(v)
    if not s:
        return ""
    s10 = s[:10].replace("-", "/")
    return s10


def fmt_date_md(v):
    s = val_str(v)
    if not s:
        return ""
    s10 = s[:10].replace("-", "/")
    parts = s10.split("/")
    if len(parts) == 3:
        return f"{int(parts[1])}/{int(parts[2])}"
    return s10


def to_sort_num(v, default=999999999):
    s = val_str(v)
    if not s:
        return (1, default, "")
    zen_to_han = str.maketrans("０１２３４５６７８９", "0123456789")
    cleaned = s.translate(zen_to_han).strip()
    if re.fullmatch(r"\d+", cleaned):
        return (0, int(cleaned), cleaned)
    return (0, default, cleaned)


def esc(text):
    s = val_str(text)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


# ==========================================
# API データ取得 & サブテーブル整形
# ==========================================
def fetch_record_by_order(order_no):
    url = f"{POCKET_BASE_URL}/api/apps/{APP_ID}/records"
    headers = {"X-At-Pocket-API-Key": POCKET_API_KEY, "Accept": "application/json"}
    params = {"query": f'field-2 = "{order_no}"'}
    try:
        response = requests.get(url, headers=headers, params=params, timeout=20)
        if response.status_code == 200:
            result = response.json()
            records = result.get("records", result.get("Data", result.get("Records", [])))
            for item in records:
                rec_body = item.get("record", item)
                merged = {**item, **rec_body}
                if val_str(merged.get("field-2", "")) == str(order_no).strip():
                    return merged
    except Exception as e:
        st.error(f"API通信エラー: {e}")
    return None


def parse_daiwari_kousei(raw_list):
    """台割（構成） field-100"""
    rows = []
    if not isinstance(raw_list, list):
        return rows
    for item in raw_list:
        rec = item.get("record", item) if isinstance(item, dict) else {}
        if not isinstance(rec, dict):
            continue
        shumoku = val_str(rec.get("field-100_2"))
        page = val_str(rec.get("field-100_3"))
        dai = val_str(rec.get("field-100_4"))
        if not any([shumoku, page, dai]):
            continue
        rows.append({
            "種目": shumoku,
            "頁": page,
            "台": dai,
        })
    return rows


def parse_daiwari_meisai(raw_list, sort_mode="shumoku_co"):
    """台割（明細） field-42（空行除外・ソート対応）"""
    rows = []
    if not isinstance(raw_list, list):
        return rows
    for item in raw_list:
        rec = item.get("record", item) if isinstance(item, dict) else {}
        if not isinstance(rec, dict):
            continue
        shumoku_co = val_str(rec.get("field-42_1"))
        junjo = val_str(rec.get("field-42_13"))
        shumoku = val_str(rec.get("field-42_2"))
        page = val_str(rec.get("field-42_3"))
        dai = val_str(rec.get("field-42_4"))
        dai_tanka = val_str(rec.get("field-42_5"))
        tanka = val_str(rec.get("field-42_6"))
        rin_hira = val_str(rec.get("field-42_11"))
        gaichusaki = val_str(rec.get("field-42_10"))
        nyuka_yotei = val_str(rec.get("field-42_12"))
        hannyubi = val_str(rec.get("field-42_7"))
        sumi = val_str(rec.get("field-42_8"))
        bikou = val_str(rec.get("field-42_9"))

        # 空行は表示しない
        check_vals = [
            shumoku, page, dai, rin_hira, gaichusaki,
            nyuka_yotei, hannyubi, sumi, bikou
        ]
        if not any(check_vals):
            continue

        rows.append({
            "種目CO": shumoku_co,
            "順序": junjo,
            "種目": shumoku,
            "頁": page,
            "台": dai,
            "台単価": dai_tanka,
            "単価": tanka,
            "リン平": rin_hira,
            "外注先": gaichusaki,
            "入荷予定日": nyuka_yotei,
            "搬入日": hannyubi,
            "済": sumi,
            "備考": bikou,
        })

    if sort_mode == "junjo":
        rows.sort(key=lambda r: (to_sort_num(r["順序"]), to_sort_num(r["種目CO"])))
    else:
        rows.sort(key=lambda r: (to_sort_num(r["種目CO"]), to_sort_num(r["順序"])))

    return rows


# ==========================================
# フォント登録（リポジトリ同階層の NotoSansJP を利用）
# ==========================================
def register_jp_fonts():
    reg_path = "NotoSansJP-Regular.ttf"
    bold_path = "NotoSansJP-Bold.ttf"
    if os.path.exists(reg_path):
        pdfmetrics.registerFont(TTFont("NotoSansJP", reg_path))
        if os.path.exists(bold_path):
            pdfmetrics.registerFont(TTFont("NotoSansJP-Bold", bold_path))
            pdfmetrics.registerFontFamily(
                "NotoSansJP",
                normal="NotoSansJP",
                bold="NotoSansJP-Bold",
                italic="NotoSansJP",
                boldItalic="NotoSansJP-Bold",
            )
            return "NotoSansJP", "NotoSansJP-Bold"
        return "NotoSansJP", "NotoSansJP"
    return "Helvetica", "Helvetica-Bold"


# ==========================================
# PDF生成（1.製本仕様書 [最大200行・頁送り] ＋ 2.製本作業履歴）
# ==========================================
def generate_combined_pdf(rec, sort_mode="shumoku_co"):
    buffer = io.BytesIO()
    font_reg, font_bold = register_jp_fonts()

    page_w, page_h = A4  # 595.27 x 841.89 pt
    margin_lr = 20
    margin_tb = 20
    usable_w = page_w - margin_lr * 2  # ~555.27 pt

    # 共通データ抽出
    order_no = val_str(rec.get("field-2"))
    customer = val_str(rec.get("field-11"))
    title_1 = val_str(rec.get("field-16"))
    title_2 = val_str(rec.get("field-17"))
    full_title = f"{title_1}  {title_2}".strip() if (title_1 and title_2) else (title_1 or title_2)
    shinkan_juhan = val_str(rec.get("field-20"))
    nouki_ymd = fmt_date_ymd(rec.get("field-46"))
    nouki_md = fmt_date_md(rec.get("field-46"))
    mihon_date = fmt_date_md(rec.get("field-50"))
    honbun_soroe = fmt_date_md(rec.get("field-58"))
    hyoushi_soroe = fmt_date_md(rec.get("field-55"))

    hiraki = val_str(rec.get("field-30"))
    tojikata = val_str(rec.get("field-32"))
    shiyou_str = f"{hiraki}{tojikata}".strip()

    busuu_raw = val_str(rec.get("field-37"))
    busuu_fmt = fmt_int_comma(busuu_raw)

    hankei = val_str(rec.get("field-27"))
    tenchi = val_str(rec.get("field-28"))
    sayuu = val_str(rec.get("field-29"))
    size_str = f"{hankei}  {tenchi} × {sayuu}".strip() if (tenchi or sayuu) else hankei

    kousei_rows = parse_daiwari_kousei(rec.get("field-100", []))
    kousei_inline = "、".join(
        [f"{r['種目']}{r['頁']}p×{r['台']}台" if r["台"] else f"{r['種目']}{r['頁']}p" for r in kousei_rows]
    )

    bikou_main = val_str(rec.get("field-85"))
    tokki_jikou = val_str(rec.get("field-75"))

    # 梱包・ラベル
    koma_busuu = val_str(rec.get("field-63"))
    koma_suu = val_str(rec.get("field-64"))
    retsu_suu = val_str(rec.get("field-65"))
    kessoku_busuu = val_str(rec.get("field-88"))

    label_shitei = val_str(rec.get("field-70"))
    label_ichi = val_str(rec.get("field-84"))
    plt_bu = val_str(rec.get("field-66"))
    plt_men = val_str(rec.get("field-67"))
    plt_dan = val_str(rec.get("field-73"))
    plt_total = val_str(rec.get("field-86"))
    weight_g = val_str(rec.get("field-68"))
    nisugata = val_str(rec.get("field-80"))
    zenkai_mihon = val_str(rec.get("field-74"))

    meisai_rows = parse_daiwari_meisai(rec.get("field-42", []), sort_mode=sort_mode)

    now_jst = datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y年%m月%d日 %H:%M")

    # ==========================================
    # ページテンプレート定義（2ページ目以降の仕様書継続ヘッダー対応）
    # ==========================================
    def draw_spec_cont_header(canvas_obj, doc_obj):
        """製本仕様書 2ページ目以降の1行ヘッダー（顧客名・誌名・部数）"""
        canvas_obj.saveState()
        y_top = page_h - 14
        canvas_obj.setFont(font_bold, 8.5)
        header_line = f"【製本仕様書（続）】 受注No:{order_no}  |  得意先:{customer}  |  誌名:{full_title}  |  部数:{busuu_fmt} 部"
        canvas_obj.drawString(margin_lr, y_top - 10, header_line[:95])
        canvas_obj.setFont(font_reg, 7.5)
        canvas_obj.drawRightString(page_w - margin_lr, y_top - 10, f"Page {doc_obj.page}")
        canvas_obj.setLineWidth(0.7)
        canvas_obj.line(margin_lr, y_top - 14, page_w - margin_lr, y_top - 14)
        canvas_obj.restoreState()

    def draw_nothing(canvas_obj, doc_obj):
        pass

    frame_first = Frame(margin_lr, margin_tb, usable_w, page_h - margin_tb * 2, id="first",
                        leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    frame_cont = Frame(margin_lr, margin_tb, usable_w, page_h - margin_tb - 34, id="cont",
                       leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    frame_hist = Frame(margin_lr, margin_tb, usable_w, page_h - margin_tb * 2, id="hist",
                       leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    doc = BaseDocTemplate(
        buffer,
        pagesize=A4,
        pageTemplates=[
            PageTemplate(id="SpecFirst", frames=[frame_first], onPage=draw_nothing),
            PageTemplate(id="SpecCont", frames=[frame_cont], onPage=draw_spec_cont_header),
            PageTemplate(id="HistoryPage", frames=[frame_hist], onPage=draw_nothing),
        ],
    )

    # スタイル定義
    st_title_big = ParagraphStyle("TitleBig", fontName=font_bold, fontSize=14, leading=17, alignment=1)
    st_sub_bold = ParagraphStyle("SubBold", fontName=font_bold, fontSize=9.5, leading=12)
    st_lbl = ParagraphStyle("Lbl", fontName=font_bold, fontSize=7.2, leading=9, alignment=1)
    st_lbl_l = ParagraphStyle("LblL", fontName=font_bold, fontSize=7.2, leading=9, alignment=0)
    st_val = ParagraphStyle("Val", fontName=font_reg, fontSize=7.8, leading=10, alignment=0)
    st_val_b = ParagraphStyle("ValB", fontName=font_bold, fontSize=8.2, leading=10.5, alignment=0)
    st_val_c = ParagraphStyle("ValC", fontName=font_reg, fontSize=7.8, leading=10, alignment=1)
    st_val_r = ParagraphStyle("ValR", fontName=font_reg, fontSize=7.8, leading=10, alignment=2)
    st_val_big = ParagraphStyle("ValBig", fontName=font_bold, fontSize=10.5, leading=13, alignment=0)
    st_tbl_h = ParagraphStyle("TblH", fontName=font_bold, fontSize=7.2, leading=9, alignment=1, textColor=colors.white)
    st_tbl_c = ParagraphStyle("TblC", fontName=font_reg, fontSize=7.3, leading=9.2, alignment=1)
    st_tbl_l = ParagraphStyle("TblL", fontName=font_reg, fontSize=7.3, leading=9.2, alignment=0)
    st_tbl_r = ParagraphStyle("TblR", fontName=font_reg, fontSize=7.3, leading=9.2, alignment=2)

    story = []
    DARK_LINE = colors.HexColor("#222222")
    BG_HEAD = colors.HexColor("#2C3E50")
    BG_SUB = colors.HexColor("#EEF2F6")
    BG_ZEBRA = colors.HexColor("#F9FBFD")

    # 次のページ（製本仕様書2ページ目以降）へ自動遷移するテンプレートを予約
    story.append(NextPageTemplate("SpecCont"))

    # ==========================================================
    # 【第1部】 製本仕様書（1ページ目〜最大200行・頁送り対応）
    # ==========================================================
    # 1. 最上段ヘッダー（受注番号 / タイトル / 発行日時）
    top_bar = Table(
        [[
            Paragraph(f"<b>受注番号: {esc(order_no)}</b>", st_sub_bold),
            Paragraph("<b>製 本 仕 様 書</b>", st_title_big),
            Paragraph(f"発行 {esc(now_jst)}", ParagraphStyle("Iss", fontName=font_reg, fontSize=7.5, leading=10, alignment=2)),
        ]],
        colWidths=[155, 245, 155]
    )
    top_bar.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(top_bar)

    # 2. 得意先・誌名・部数・刷数ブロック
    info_tbl = Table(
        [
            [
                Paragraph("得意先名", st_lbl),
                Paragraph(f"<b>{esc(customer)}</b>", st_val_b),
                Paragraph("新刊/重版", st_lbl),
                Paragraph(esc(shinkan_juhan), st_val_c),
                Paragraph("受注部数", st_lbl),
                Paragraph(f"<b>{esc(busuu_fmt)} 部</b>", ParagraphStyle("Bus", fontName=font_bold, fontSize=10, leading=12, alignment=2)),
            ],
            [
                Paragraph("誌名", st_lbl),
                Paragraph(f"<b>{esc(full_title)}</b>", st_val_big),
                "", "",
                Paragraph("重量(g)", st_lbl),
                Paragraph(f"{esc(weight_g)} g" if weight_g else "", st_val_r),
            ],
        ],
        colWidths=[48, 257, 48, 62, 48, 92]
    )
    info_tbl.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.0, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, DARK_LINE),
        ("BACKGROUND", (0, 0), (0, -1), BG_SUB),
        ("BACKGROUND", (2, 0), (2, 0), BG_SUB),
        ("BACKGROUND", (4, 0), (4, -1), BG_SUB),
        ("SPAN", (1, 1), (3, 1)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(info_tbl)
    story.append(Spacer(1, 3))

    # 3. 仕上寸法 / 仕様 / 納期・揃日 / 台割（構成）ブロック
    # 台割構成（右側に配置：数値が無くても高さ6mmで7行の枠を確保）
    kousei_data = [[Paragraph("台割（構成）", st_lbl), Paragraph("頁×台", st_lbl)]]
    display_kousei = kousei_rows[:7]
    for kr in display_kousei:
        pt_txt = f"{kr['頁']}p × {kr['台']}台" if kr["台"] else f"{kr['頁']}p"
        kousei_data.append([Paragraph(esc(kr["種目"]), st_val), Paragraph(esc(pt_txt), st_val_r)])
    while len(kousei_data) < 8:  # ヘッダー1行 + データ7行 = 8行
        kousei_data.append([Paragraph("", st_val), Paragraph("", st_val)])

    # ヘッダー16pt + データ7行 × 6mm(17.01pt) = 約135pt
    kousei_row_heights = [16] + [6 * mm] * 7
    t_kousei = Table(kousei_data, colWidths=[95, 65], rowHeights=kousei_row_heights)
    t_kousei.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("BACKGROUND", (0, 0), (-1, 0), BG_SUB),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))

    # 左側（寸法・仕様・日程：右側の台割構成表の高さと綺麗に揃える）
    left_spec_row_heights = [33.5, 33.5, 34.0, 34.0]
    t_left_spec = Table(
        [
            [
                Paragraph("仕上<br/>寸法", st_lbl),
                Paragraph("判型", st_lbl), Paragraph(f"<b>{esc(hankei)}</b>", st_val_c),
                Paragraph("天地", st_lbl), Paragraph(f"{esc(tenchi)} mm" if tenchi else "", st_val_r),
                Paragraph("左右", st_lbl), Paragraph(f"{esc(sayuu)} mm" if sayuu else "", st_val_r),
            ],
            [
                Paragraph("製本<br/>仕様", st_lbl),
                Paragraph("開き", st_lbl), Paragraph(f"<b>{esc(hiraki)}</b>", st_val_c),
                Paragraph("綴方", st_lbl), Paragraph(f"<b>{esc(tojikata)}</b>", st_val_c),
                "", "",
            ],
            [
                Paragraph("日程<br/>管理", st_lbl),
                Paragraph("納期", st_lbl), Paragraph(f"<b>{esc(nouki_md)}</b>", st_val_c),
                Paragraph("見本日", st_lbl), Paragraph(esc(mihon_date), st_val_c),
                Paragraph("表紙揃", st_lbl), Paragraph(esc(hyoushi_soroe), st_val_c),
            ],
            [
                "",
                Paragraph("本文揃", st_lbl), Paragraph(esc(honbun_soroe), st_val_c),
                Paragraph("前回見本", st_lbl), Paragraph(esc(zenkai_mihon), st_val_c),
                "", "",
            ],
        ],
        colWidths=[32, 42, 68, 42, 68, 42, 96],
        rowHeights=left_spec_row_heights
    )
    t_left_spec.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("BACKGROUND", (0, 0), (0, -1), BG_SUB),
        ("BACKGROUND", (1, 0), (1, -1), BG_SUB),
        ("BACKGROUND", (3, 0), (3, -1), BG_SUB),
        ("BACKGROUND", (5, 0), (5, 2), BG_SUB),
        ("SPAN", (4, 1), (6, 1)),
        ("SPAN", (0, 2), (0, 3)),
        ("SPAN", (4, 3), (6, 3)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))

    mid_wrapper = Table([[t_left_spec, "", t_kousei]], colWidths=[390, 5, 160])
    mid_wrapper.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(mid_wrapper)
    story.append(Spacer(1, 3))

    # 4. 包装・梱包・ラベル・備考・特記事項ブロック（特記事項は高さ18mm）
    kessoku_formula = f"1駒 {esc(koma_busuu)}部 × {esc(koma_suu)}駒 × {esc(retsu_suu)}列 = {esc(kessoku_busuu)}部"
    plt_formula = f"{esc(plt_bu)}部 × {esc(plt_men)}面 × {esc(plt_dan)}段 = {esc(plt_total)}部 / パレット"

    pack_tbl = Table(
        [
            [
                Paragraph("包装<br/>梱包", st_lbl),
                Paragraph("荷姿", st_lbl), Paragraph(esc(nisugata), st_val),
                Paragraph("結束", st_lbl), Paragraph(kessoku_formula, st_val),
            ],
            [
                "",
                Paragraph("パレット", st_lbl), Paragraph(plt_formula, st_val),
                Paragraph("ラベル指定", st_lbl), Paragraph(esc(label_shitei), st_val),
            ],
            [
                Paragraph("備考<br/>特記", st_lbl),
                Paragraph("ラベル位置", st_lbl), Paragraph(esc(label_ichi), st_val),
                Paragraph("備考", st_lbl), Paragraph(esc(bikou_main), st_val),
            ],
            [
                "",
                Paragraph("特記事項", st_lbl), Paragraph(f"<b>{esc(tokki_jikou)}</b>", st_val_b),
                "", "",
            ],
        ],
        colWidths=[32, 52, 195, 52, 224],
        rowHeights=[None, None, None, 18 * mm]
    )
    pack_tbl.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.8, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("BACKGROUND", (0, 0), (0, -1), BG_SUB),
        ("BACKGROUND", (1, 0), (1, -1), BG_SUB),
        ("BACKGROUND", (3, 0), (3, 2), BG_SUB),
        ("SPAN", (0, 0), (0, 1)),
        ("SPAN", (0, 2), (0, 3)),
        ("SPAN", (2, 3), (4, 3)),
        ("VALIGN", (0, 0), (-1, 2), "MIDDLE"),
        ("VALIGN", (1, 3), (1, 3), "MIDDLE"),
        ("VALIGN", (2, 3), (4, 3), "TOP"),
        ("TOPPADDING", (0, 0), (-1, 2), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, 2), 2.5),
        ("TOPPADDING", (2, 3), (4, 3), 4),
        ("BOTTOMPADDING", (2, 3), (4, 3), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(pack_tbl)
    story.append(Spacer(1, 4))

    # 5. 台割（明細）テーブル（最大200行・repeatRows=1 で自動頁送り）
    meisai_col_widths = [24, 115, 34, 34, 48, 86, 48, 48, 24, 94]
    meisai_table_data = [[
        Paragraph("No", st_tbl_h),
        Paragraph("種目", st_tbl_h),
        Paragraph("頁", st_tbl_h),
        Paragraph("台", st_tbl_h),
        Paragraph("リン/平", st_tbl_h),
        Paragraph("外注先", st_tbl_h),
        Paragraph("入荷予定", st_tbl_h),
        Paragraph("搬入日", st_tbl_h),
        Paragraph("済", st_tbl_h),
        Paragraph("摘要・備考", st_tbl_h),
    ]]

    if meisai_rows:
        for idx, mr in enumerate(meisai_rows[:200], start=1):
            meisai_table_data.append([
                Paragraph(str(idx), st_tbl_c),
                Paragraph(esc(mr["種目"]), st_tbl_l),
                Paragraph(esc(mr["頁"]), st_tbl_r),
                Paragraph(esc(mr["台"]), st_tbl_r),
                Paragraph(esc(mr["リン平"]), st_tbl_c),
                Paragraph(esc(mr["外注先"]), st_tbl_l),
                Paragraph(esc(fmt_date_md(mr["入荷予定日"])), st_tbl_c),
                Paragraph(esc(fmt_date_md(mr["搬入日"])), st_tbl_c),
                Paragraph("済" if mr["済"] else "", st_tbl_c),
                Paragraph(esc(mr["備考"]), st_tbl_l),
            ])
    else:
        for idx in range(1, 9):
            meisai_table_data.append([
                Paragraph(str(idx), st_tbl_c),
                "", "", "", "", "", "", "", "", ""
            ])

    t_meisai = Table(meisai_table_data, colWidths=meisai_col_widths, repeatRows=1)
    m_styles = [
        ("BOX", (0, 0), (-1, -1), 1.0, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("BACKGROUND", (0, 0), (-1, 0), BG_HEAD),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    for r_i in range(2, len(meisai_table_data), 2):
        m_styles.append(("BACKGROUND", (0, r_i), (-1, r_i), BG_ZEBRA))
    t_meisai.setStyle(TableStyle(m_styles))
    story.append(t_meisai)
    story.append(Spacer(1, 5))

    # 6. 仕様書末尾フッター枠（手書きデータ領域は高さ12mm）
    spec_footer_tbl = Table(
        [
            [
                Paragraph("完成数", st_lbl),
                Paragraph("予備", st_lbl),
                Paragraph("バインダーメーター", st_lbl),
                Paragraph("丁合メーター", st_lbl),
                Paragraph("記入", st_lbl),
                Paragraph("検印", st_lbl),
            ],
            [
                Paragraph("", st_val),
                Paragraph("", st_val),
                Paragraph("", st_val),
                Paragraph("", st_val),
                Paragraph("", st_val),
                Paragraph("", st_val),
            ],
            [
                Paragraph("<b>株式会社 ジーブック</b>　　電話: 049-259-9701　Fax: 049-259-9885",
                          ParagraphStyle("Co", fontName=font_bold, fontSize=8.5, leading=11, alignment=2)),
                "", "", "", "", ""
            ]
        ],
        colWidths=[95, 75, 125, 120, 70, 70],
        rowHeights=[None, 12 * mm, None]
    )
    spec_footer_tbl.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, 1), 0.9, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, 1), 0.5, DARK_LINE),
        ("BACKGROUND", (0, 0), (-1, 0), BG_SUB),
        ("SPAN", (0, 2), (-1, 2)),
        ("VALIGN", (0, 0), (-1, 1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, 0), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2.5),
        ("TOPPADDING", (0, 2), (-1, 2), 4),
    ]))
    story.append(spec_footer_tbl)

    # ==========================================================
    # 改ページ → 【第2部】 製本作業履歴（1ページ構成）
    # ==========================================================
    story.append(NextPageTemplate("HistoryPage"))
    story.append(PageBreak())

    # タイトル
    story.append(Paragraph("<b>製 本 作 業 履 歴</b>", st_title_big))
    story.append(Spacer(1, 4))

    # 表1：基本情報（抽出データ＋生産記録欄）
    h_tbl1 = Table(
        [
            [
                Paragraph("誌名", st_lbl),
                Paragraph(f"<b>{esc(full_title)}</b>", st_val_big),
                Paragraph("新刊/重版", st_lbl),
                Paragraph(esc(shinkan_juhan), st_val_c),
            ],
            [
                Paragraph("受注番号", st_lbl),
                Paragraph(f"<b>{esc(order_no)}</b>", st_val_b),
                Paragraph("生産時間", st_lbl),
                Paragraph("", st_val),
            ],
            [
                Paragraph("納期", st_lbl),
                Paragraph(f"<b>{esc(nouki_ymd)}</b>", st_val_b),
                Paragraph("生産日期", st_lbl),
                Paragraph("", st_val),
            ],
            [
                Paragraph("得意先名", st_lbl),
                Paragraph(esc(customer), st_val),
                Paragraph("製本機械", st_lbl),
                Paragraph("", st_val),
            ],
        ],
        colWidths=[65, 290, 70, 130]
    )
    h_tbl1.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.0, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, DARK_LINE),
        ("BACKGROUND", (0, 0), (0, -1), BG_SUB),
        ("BACKGROUND", (2, 0), (2, -1), BG_SUB),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(h_tbl1)
    story.append(Spacer(1, 4))

    # 表2：仕様書と製品とのチェック（特記事項は高さを+7mm拡張）
    h_tbl2 = Table(
        [
            [Paragraph("<b>仕様書と製品とのチェック</b>", st_lbl_l), "", "", "", "", ""],
            [
                Paragraph("仕様", st_lbl),
                Paragraph(f"<b>{esc(shiyou_str)}</b>", st_val_b),
                Paragraph("☐", st_val_c),
                Paragraph("台割", st_lbl),
                Paragraph(esc(kousei_inline), st_val),
                Paragraph("☐", st_val_c),
            ],
            [
                Paragraph("受注部数", st_lbl),
                Paragraph(f"<b>{esc(busuu_fmt)} 部</b>", st_val_b),
                Paragraph("☐", st_val_c),
                Paragraph("確認者", st_lbl),
                Paragraph("", st_val),
                "",
            ],
            [
                Paragraph("サイズ", st_lbl),
                Paragraph(f"<b>{esc(size_str)}</b>", st_val_b),
                Paragraph("☐", st_val_c),
                Paragraph("特記事項", st_lbl),
                Paragraph(esc(tokki_jikou), st_val),
                "",
            ],
        ],
        colWidths=[58, 145, 24, 52, 252, 24],
        rowHeights=[None, None, None, 13 * mm]  # 通常約6mm + 7mm = 13mm
    )
    h_tbl2.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.0, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, DARK_LINE),
        ("BACKGROUND", (0, 0), (-1, 0), BG_SUB),
        ("BACKGROUND", (0, 1), (0, -1), BG_SUB),
        ("BACKGROUND", (3, 1), (3, -1), BG_SUB),
        ("SPAN", (0, 0), (-1, 0)),
        ("SPAN", (4, 2), (5, 2)),
        ("SPAN", (4, 3), (5, 3)),
        ("VALIGN", (0, 0), (-1, 2), "MIDDLE"),
        ("VALIGN", (0, 3), (3, 3), "MIDDLE"),
        ("VALIGN", (4, 3), (5, 3), "TOP"),
        ("TOPPADDING", (0, 0), (-1, 2), 2.8),
        ("BOTTOMPADDING", (0, 0), (-1, 2), 2.8),
        ("TOPPADDING", (4, 3), (5, 3), 3.5),
        ("BOTTOMPADDING", (4, 3), (5, 3), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(h_tbl2)
    story.append(Spacer(1, 5))

    # 表3（ここから下は工場での手書き用枠組み）：単位が「部」のところは右寄せ
    st_hw = ParagraphStyle("HW", fontName=font_reg, fontSize=7.2, leading=9.5, alignment=0)
    st_hw_c = ParagraphStyle("HWC", fontName=font_reg, fontSize=7.2, leading=9.5, alignment=1)
    st_hw_r = ParagraphStyle("HWR", fontName=font_reg, fontSize=7.2, leading=9.5, alignment=2)

    h_tbl3 = Table(
        [
            [
                Paragraph("<b>丁　合</b>", st_lbl), "",
                Paragraph("<b>バインダー</b>", st_lbl), "",
                Paragraph("<b>三方断裁</b>", st_lbl), "",
            ],
            [
                Paragraph("ノンブル確認", st_hw), Paragraph("OK ・ NG", st_hw_c),
                Paragraph("測長値", st_hw), Paragraph("　　　mm  許容値 +　　mm", st_hw),
                Paragraph("寸法", st_hw), Paragraph("　　　mm × 　　　mm", st_hw),
            ],
            [
                Paragraph("乱丁確認", st_hw), Paragraph("OK ・ NG", st_hw_c),
                Paragraph("ウェイト設定値", st_hw), Paragraph("　　　g   許容値 ±　　g", st_hw),
                Paragraph("仕上がり", st_hw), Paragraph("(天)　　mm (地)　　mm", st_hw),
            ],
            [
                Paragraph("厚みレベル確認", st_hw), Paragraph("OK ・ NG", st_hw_c),
                Paragraph("最軽量値", st_hw), Paragraph("　　　g   ☐小", st_hw),
                Paragraph("切替本廃棄数", st_hw), Paragraph("部", st_hw_r),
            ],
            [
                Paragraph("メーター", st_hw), Paragraph("", st_hw),
                Paragraph("引っ張り強度", st_hw), Paragraph("　　kg (500g/cm) 基準値　　kg", st_hw),
                Paragraph("検品数", st_hw), Paragraph("部", st_hw_r),
            ],
            [
                Paragraph("担当者", st_hw), Paragraph("", st_hw),
                Paragraph("ミーリング量", st_hw), Paragraph("　　mm  ☐横糊確認 ☐筋入確認", st_hw),
                Paragraph("担当者", st_hw), Paragraph("", st_hw),
            ],
            [
                "", "",
                Paragraph("メーター / 担当", st_hw), Paragraph("", st_hw),
                "", "",
            ],
        ],
        colWidths=[65, 85, 72, 148, 65, 120]
    )
    h_tbl3.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.0, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, DARK_LINE),
        ("BACKGROUND", (0, 0), (-1, 0), BG_SUB),
        ("SPAN", (0, 0), (1, 0)),
        ("SPAN", (2, 0), (3, 0)),
        ("SPAN", (4, 0), (5, 0)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3.0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.0),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(h_tbl3)
    story.append(Spacer(1, 5))

    # 表4：品質管理チェック（手書きチェック枠）
    h_tbl4 = Table(
        [
            [Paragraph("<b>品質管理チェック</b>", st_lbl), Paragraph("<b>項　目</b>", st_lbl), Paragraph("<b>チェック</b>", st_lbl)],
            [Paragraph("丁合", st_lbl), Paragraph("各折丁の色落ち・擦れはないか？", st_hw), Paragraph("☐", st_hw_c)],
            ["", Paragraph("CCDカメラの登録画面の類似がないか？", st_hw), Paragraph("☐", st_hw_c)],
            [Paragraph("バインダー", st_lbl), Paragraph("フィーダー部分にフエルトが貼られているか？（宝印刷厳守）", st_hw), Paragraph("☐", st_hw_c)],
            ["", Paragraph("表裏のキズ・擦れはないか？", st_hw), Paragraph("☐", st_hw_c)],
            [Paragraph("三方", st_lbl), Paragraph("擦れ・キズはないか？", st_hw), Paragraph("☐", st_hw_c)],
            ["", Paragraph("スタート本25部に異常はないか？（宝印刷厳守）", st_hw), Paragraph("☐", st_hw_c)],
        ],
        colWidths=[75, 425, 55]
    )
    h_tbl4.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.0, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, DARK_LINE),
        ("BACKGROUND", (0, 0), (-1, 0), BG_SUB),
        ("BACKGROUND", (0, 1), (0, -1), BG_SUB),
        ("SPAN", (0, 1), (0, 2)),
        ("SPAN", (0, 3), (0, 4)),
        ("SPAN", (0, 5), (0, 6)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.8),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(h_tbl4)
    story.append(Spacer(1, 5))

    # 表5：検品者・包装者・断裁前不良・不良内訳・検品数集計・確認印（単位「部」はすべて右寄せ）
    h_tbl5 = Table(
        [
            [
                Paragraph("検品者", st_lbl), Paragraph("", st_hw),
                Paragraph("時間", st_lbl), Paragraph("", st_hw),
                Paragraph("包装者", st_lbl), Paragraph("", st_hw),
                Paragraph("梱包単位", st_lbl), Paragraph("部", st_hw_r),
            ],
            [
                Paragraph("<b>断裁前不良</b>", st_lbl), "", "", "", "", "",
                Paragraph("<b>備考欄（不良時の対応等）</b>", st_lbl), "",
            ],
            [
                Paragraph("増落丁", st_hw), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                Paragraph("部", st_hw_r), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                "", "",
            ],
            [
                Paragraph("測長", st_hw), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                Paragraph("部", st_hw_r), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                "", "",
            ],
            [
                Paragraph("停止", st_hw), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                Paragraph("部", st_hw_r), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                "", "",
            ],
            [
                Paragraph("その他", st_hw), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                Paragraph("部", st_hw_r), Paragraph("部", st_hw_r), Paragraph("部", st_hw_r),
                "", "",
            ],
            [
                Paragraph("<b>不良内訳</b>", st_lbl), Paragraph("汚れ", st_hw), Paragraph("部", st_hw_r),
                Paragraph("折れ込み", st_hw), Paragraph("部", st_hw_r), Paragraph("その他", st_hw),
                Paragraph("部", st_hw_r), "",
            ],
            [
                "", Paragraph("キズ", st_hw), Paragraph("部", st_hw_r),
                Paragraph("シワ", st_hw), Paragraph("部", st_hw_r), Paragraph("<b>不良合計</b>", st_lbl),
                Paragraph("部", st_hw_r), "",
            ],
            [
                Paragraph("検品数 a", st_lbl), Paragraph("良品数 b", st_lbl),
                Paragraph("不良数 c", st_lbl), Paragraph("予備数 d", st_lbl),
                Paragraph("* a = b + c + d", st_hw_c),
                Paragraph("記入者", st_lbl), Paragraph("確認者", st_lbl), Paragraph("検印", st_lbl),
            ],
            [
                Paragraph("<br/>部", st_hw_r), Paragraph("<br/>部", st_hw_r),
                Paragraph("<br/>部", st_hw_r), Paragraph("<br/>部", st_hw_r),
                Paragraph("", st_hw_c),
                Paragraph("<br/>　", st_hw_c), Paragraph("<br/>　", st_hw_c), Paragraph("<br/>　", st_hw_c),
            ],
        ],
        colWidths=[65, 65, 65, 65, 75, 70, 75, 75]
    )
    h_tbl5.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.0, DARK_LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, DARK_LINE),
        ("BACKGROUND", (0, 0), (0, 0), BG_SUB),
        ("BACKGROUND", (2, 0), (2, 0), BG_SUB),
        ("BACKGROUND", (4, 0), (4, 0), BG_SUB),
        ("BACKGROUND", (6, 0), (6, 0), BG_SUB),
        ("BACKGROUND", (0, 1), (-1, 1), BG_SUB),
        ("BACKGROUND", (0, 6), (0, 7), BG_SUB),
        ("BACKGROUND", (0, 8), (-1, 8), BG_SUB),
        ("SPAN", (0, 1), (5, 1)),
        ("SPAN", (6, 1), (7, 1)),
        ("SPAN", (6, 2), (7, 5)),
        ("SPAN", (0, 6), (0, 7)),
        ("SPAN", (6, 6), (7, 6)),
        ("SPAN", (6, 7), (7, 7)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.8),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(h_tbl5)

    doc.build(story)
    buffer.seek(0)
    return buffer.getvalue()


# ==========================================
# メインUI
# ==========================================
col_in1, col_in2 = st.columns([3, 2])
with col_in1:
    input_order_no = st.text_input(
        "受注番号（field-2）を入力してください",
        value=url_order_no,
        placeholder="例: 031317"
    )
with col_in2:
    sort_label = st.radio(
        "台割明細の並び順",
        options=["種目CO順（標準）", "順序（field-42_13）順"],
        horizontal=True
    )
sort_mode = "junjo" if "順序" in sort_label else "shumoku_co"

if input_order_no:
    with st.spinner(f"受注番号 {input_order_no} のデータを @pocket から取得中..."):
        rec = fetch_record_by_order(input_order_no)

    if rec:
        st.success("✨ 受注データの取得に成功しました！")

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("受注番号", val_str(rec.get("field-2")))
        c2.metric("得意先名", val_str(rec.get("field-11")))
        c3.metric("受注部数", f"{fmt_int_comma(rec.get('field-37'))} 部")
        c4.metric("納期", fmt_date_ymd(rec.get("field-46")))

        t1 = val_str(rec.get("field-16"))
        t2 = val_str(rec.get("field-17"))
        st.write(f"**誌名:** {t1} {t2}")

        meisai_preview = parse_daiwari_meisai(rec.get("field-42", []), sort_mode=sort_mode)
        st.write(f"**有効な台割明細行数:** {len(meisai_preview)} 行")

        pdf_bytes = generate_combined_pdf(rec, sort_mode=sort_mode)
        safe_order = re.sub(r'[\\/:*?"<>|]', "_", val_str(rec.get("field-2")))
        st.download_button(
            label="📥 製本仕様書 ＆ 製本作業履歴 PDFをダウンロード",
            data=pdf_bytes,
            file_name=f"製本仕様書_作業履歴_{safe_order}.pdf",
            mime="application/pdf",
            type="primary"
        )
    else:
        st.error(f"❌ 受注番号「{input_order_no}」に一致するレコードが見つかりませんでした。")
