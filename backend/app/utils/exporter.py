"""Generate invite codes/links/QR and Vietnamese PDF itineraries."""
from __future__ import annotations

import base64
import io
import math
import os
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode
from xml.sax.saxutils import escape

from app.core.config import settings


def generate_invite_code() -> str:
    """Generate a 10-character code compatible with Trip.invite_code."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "TW-" + "".join(secrets.choice(alphabet) for _ in range(7))


def build_invite_links(code: str) -> dict[str, str]:
    """Build an app deep link and a configurable web join URL."""
    code = quote(code.strip().upper(), safe="-")
    base = os.getenv("TRIPWISE_WEB_JOIN_URL", "").strip()
    scheme = settings.MOBILE_DEEP_LINK_SCHEME.rstrip(":/")
    deep = f"{scheme}://join/{code}"
    if base:
        separator = "&" if "?" in base else "?"
        web = base + separator + urlencode({"join_code": code})
    else:
        web = deep
    return {"invite_link": web, "deep_link": deep}


def generate_invite_qr(link: str) -> str:
    """Return a PNG QR code data URI, generated locally without a third party."""
    import qrcode
    image = qrcode.make(link)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _register_fonts() -> tuple[str, str]:
    """Use locally installed Unicode fonts; support Windows and Linux."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    regular, bold = os.getenv("TRIPWISE_PDF_FONT"), os.getenv("TRIPWISE_PDF_FONT_BOLD")
    candidates = [(regular, bold or regular),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
        (str(Path(os.getenv("WINDIR", "C:/Windows"))/"Fonts/arial.ttf"), str(Path(os.getenv("WINDIR", "C:/Windows"))/"Fonts/arialbd.ttf")),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf")]
    for normal_path, bold_path in candidates:
        if normal_path and Path(normal_path).is_file():
            try:
                pdfmetrics.registerFont(TTFont("TripWise", normal_path))
                pdfmetrics.registerFont(TTFont("TripWiseBold", bold_path if bold_path and Path(bold_path).is_file() else normal_path))
                pdfmetrics.registerFontFamily("TripWise", normal="TripWise", bold="TripWiseBold", italic="TripWise", boldItalic="TripWiseBold")
                return "TripWise", "TripWiseBold"
            except Exception:
                continue
    raise RuntimeError("Chưa tìm thấy font Unicode. Cấu hình TRIPWISE_PDF_FONT và TRIPWISE_PDF_FONT_BOLD.")


def _map_drawing(items: list[dict[str, Any]], font: str, width: float = 480):
    """Draw a static GPS schematic. Lines are not verified road geometry."""
    from reportlab.graphics.shapes import Drawing, Rect, Circle, Line, String
    from reportlab.lib import colors
    points = []
    for index, item in enumerate(items, 1):
        try:
            lat, lng = float(item["latitude"]), float(item["longitude"])
            if math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180:
                points.append((index, lat, lng))
        except (KeyError, TypeError, ValueError):
            continue
    if not points:
        return None
    height = 175
    drawing = Drawing(width, height)
    drawing.add(Rect(0, 0, width, height, fillColor=colors.HexColor("#F3F7F3"), strokeColor=colors.HexColor("#D0DED3")))
    lats, lngs = [p[1] for p in points], [p[2] for p in points]
    minlat, maxlat = min(lats), max(lats)
    minlng, maxlng = min(lngs), max(lngs)
    cosine = max(0.01, math.cos(math.radians(sum(lats)/len(lats))))
    span_x, span_y = (maxlng-minlng)*cosine, maxlat-minlat
    scale = min((width-55)/max(span_x, 0.0001), (height-50)/max(span_y, 0.0001))
    coords = [(i, width/2+(lng-(minlng+maxlng)/2)*cosine*scale, height/2+(lat-(minlat+maxlat)/2)*scale) for i, lat, lng in points]
    for (i,x,y), (j,a,b) in zip(coords, coords[1:]):
        if j == i+1:
            drawing.add(Line(x,y,a,b,strokeColor=colors.HexColor("#5D8C68"),strokeWidth=1.6,strokeDashArray=[4,3]))
    for i,x,y in coords:
        drawing.add(Circle(x,y,8,fillColor=colors.HexColor("#1E3F20"),strokeColor=colors.white))
        drawing.add(String(x,y-3,str(i),fontName=font,fontSize=7,fillColor=colors.white,textAnchor="middle"))
    drawing.add(String(width-15,height-15,"N ↑",fontName=font,fontSize=9,fillColor=colors.HexColor("#1E3F20"),textAnchor="end"))
    return drawing


def export_trip_pdf(trip: dict[str, Any]) -> bytes:
    """Export the persisted itinerary, GPS schematics, budget and checklist."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
    font, bold = _register_fonts()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=42, rightMargin=42, topMargin=44, bottomMargin=42, title=str(trip.get("title", "TripWise")))
    green = colors.HexColor("#1E3F20")
    body = ParagraphStyle("body",fontName=font,fontSize=9,leading=14,textColor=colors.HexColor("#24352A"),spaceAfter=4)
    title = ParagraphStyle("title",parent=body,fontName=bold,fontSize=22,leading=28,textColor=green,spaceAfter=10)
    heading = ParagraphStyle("heading",parent=body,fontName=bold,fontSize=14,leading=19,textColor=green,spaceBefore=12,spaceAfter=6)
    small = ParagraphStyle("small",parent=body,fontSize=8,leading=11)
    head_cell = ParagraphStyle("headcell",parent=body,fontName=bold,textColor=colors.white)
    def p(value: Any, style=body):
        return Paragraph(escape(str(value if value is not None else "—")).replace("\n", "<br/>"), style)
    def amount(value: Any) -> str:
        if value is None:
            return "Chưa rõ"
        return f"{float(value):,.2f}".rstrip("0").rstrip(".").replace(",", " ") + " đ"
    def table(headers, rows, widths):
        data = [[p(v, head_cell) for v in headers]] + [[p(v,small) for v in row] for row in rows]
        t = Table(data,colWidths=widths,repeatRows=1,hAlign="LEFT")
        t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),green),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#F4F7F4")]),("VALIGN",(0,0),(-1,-1),"TOP"),("BOTTOMPADDING",(0,0),(-1,-1),7),("TOPPADDING",(0,0),(-1,-1),6),("LINEBELOW",(0,0),(-1,0),0.5,green)]))
        return t
    story = [p("TRIPWISE • LỊCH TRÌNH DU LỊCH",small),p(trip.get("title","Chuyến đi"),title),p(f"{trip.get('destination','')} | {trip.get('start_date','')} – {trip.get('end_date','')} | {trip.get('num_people',1)} thành viên"),p(f"Trạng thái: {trip.get('status','')}"),Spacer(1,10)]
    for day in trip.get("days", []):
        items = day.get("items", [])
        story.append(p(f"Ngày {day['day_number']} • {day.get('date','')}",heading))
        rows = [[i,f"{item.get('start_time','')} – {item.get('end_time','')}",f"{item.get('place_name','Địa điểm')}\n{item.get('address') or ''}",amount(item.get("estimated_cost"))] for i,item in enumerate(items,1)]
        if rows:
            story.append(table(["#","Giờ","Địa điểm","Chi phí dự kiến"],rows,[24,102,245,140]))
        else:
            story.append(p("Chưa có địa điểm."))
        map_drawing = _map_drawing(items,font,width=doc.width)
        if map_drawing:
            story.extend([Spacer(1,8),KeepTogether([map_drawing,p("Sơ đồ GPS tĩnh: số thứ tự tương ứng bảng; nét đứt chỉ nối các tọa độ, không phải đường đi thực tế.",small)])])
    budget = trip.get("budget_summary") or {}
    story.extend([p("Ngân sách",heading),p(f"Dự kiến: {amount(budget.get('total_budget'))} | Chi phí đã biết: {amount(budget.get('total_estimated'))}"),p("Chi phí chưa có dữ liệu không được xem là miễn phí.",small)])
    categories = budget.get("categories",[])
    if categories:
        story.append(table(["Hạng mục","Phân bổ","Chi phí đã biết"],[[c.get("label",c.get("key")),amount(c.get("allocated")),amount(c.get("estimated"))] for c in categories],[211,150,150]))
    if "expenses_summary" in trip:
        exp = trip["expenses_summary"]
        story.append(p(f"Chi tiêu thực tế: {amount(exp.get('total_expenses'))}"))
    story.append(p("Checklist chuẩn bị",heading))
    for item in trip.get("checklist",[]):
        if isinstance(item,dict):
            story.append(p(("✓ " if item.get("checked") else "□ ")+str(item.get("label", ""))))
        else:
            story.append(p("□ "+str(item)))
    if not trip.get("checklist"):
        story.append(p("Chưa có checklist."))
    warnings=trip.get("feasibility_warnings",[])
    if warnings:
        story.append(p("Lưu ý",heading))
        for warning in warnings:
            story.append(p(warning.get("message","") if isinstance(warning,dict) else warning,small))
    def footer(canvas, document):
        canvas.setStrokeColor(colors.HexColor("#D0DED3")); canvas.line(42,32,A4[0]-42,32)
        canvas.setFont(font,8); canvas.setFillColor(green); canvas.drawString(42,20,"TripWise | Lịch trình đã lưu"); canvas.drawRightString(A4[0]-42,20,str(document.page))
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return buf.getvalue()
