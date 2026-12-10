import os
from datetime import datetime
from bidi.algorithm import get_display
from reportlab.lib.pagesizes import A5
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import fields, signers
from app.translations import _hebrew

def receipt_file_name(receipt_num, apartment_number, payment_date):
    """Signed_Kabala_<номер квитанции>_<квартира>_<ГГГГ_ММ_ДД>.pdf"""
    return f"Signed_Kabala_{receipt_num}_{apartment_number}_{payment_date.strftime('%Y_%m_%d')}.pdf"

def generate_receipt_for_payment(payment, group=None, receipt_num=None):
    """
    Генерирует подписанный PDF-квитанцию для конкретного объекта Payment
    и возвращает путь к готовому файлу.
    group — все части одного платежа (если он был разделён между категориями/свободным балансом):
    в квитанции указывается общая сумма и разбивка по категориям.
    """
    # Базовые пути (относительно корня проекта или абсолютные)
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    
    OUTPUT_DIR = os.path.join(BASE_DIR, 'Receipts')
    if not os.path.exists(OUTPUT_DIR):
        os.makedirs(OUTPUT_DIR)

    # Ассеты (шрифты, печати, ключи)
    FONT_PATH = os.path.join(BASE_DIR, 'app', 'assets', 'Arial.ttf')
    FONT_BOLD_PATH = os.path.join(BASE_DIR, 'app', 'assets', 'ArialBold.ttf')

    STAMP_IMAGE = os.path.join(BASE_DIR, 'app', 'assets', 'stamp.png')
    LOGO_IMAGE = os.path.join(BASE_DIR, 'app', 'assets', 'logo.png')
    MAKOR_IMAGE = os.path.join(BASE_DIR, 'app', 'assets', 'original.png')
    KEY_FILE_P12 = os.path.join(BASE_DIR, 'app', 'cert', 'vaad_key.p12')
    KEY_PASSWORD = '1234'

    # Регистрация шрифтов (безопасная проверка)
    try:
        pdfmetrics.registerFont(TTFont('Arial', FONT_PATH))
        pdfmetrics.registerFont(TTFont('ArialBold', FONT_BOLD_PATH))
    except Exception as e:
        print(f"{_hebrew('font_register_error')}: {e}")
        pass  # Если шрифты уже зарегистрированы ранее

    # Собираем данные из связанных моделей вашого приложения:
    msd = str(payment.id)
    date_val = payment.date.strftime('%d.%m.%Y') if payment.date else datetime.now().strftime('%d.%m.%Y')
    group = group or [payment]
    amount = f"{round(sum(p.amount for p in group), 2):g}" if len(group) > 1 else str(payment.amount)
    appt = str(payment.apartment.number) if payment.apartment else "—"
    
    # Имя плательщика (берем жильца или владельца квартиры, либо «מושכר» / фамилию)
    residents = payment.apartment.residents if payment.apartment else []
    last_name = residents[0].username if residents else _hebrew('receipt_default_payer') # дефолт или фамилия
    
    period = payment.category.name if payment.category else _hebrew('receipt_default_period')
    method = _hebrew('receipt_payment_method')
    receipt_num = receipt_num or payment.receipt_number or str(payment.id).zfill(6)

    # Разбивка по категориям для платежа из нескольких частей
    breakdown = []
    if len(group) > 1:
        sums = {}
        for p in group:
            name = p.category.name if p.category else _hebrew('receipt_free_balance')
            sums[name] = round(sums.get(name, 0) + p.amount, 2)
        free_name = _hebrew('receipt_free_balance')
        # Категории — по порядку, нераспределённый остаток — последним
        breakdown = [(n, v) for n, v in sums.items() if n != free_name] + \
                    [(n, v) for n, v in sums.items() if n == free_name]

    temp_file_name = os.path.join(OUTPUT_DIR, f"temp_Kabala_{msd}.pdf")
    final_file_name = os.path.join(OUTPUT_DIR, receipt_file_name(receipt_num, appt, payment.date))

    # --- Генерация PDF через ReportLab ---
    c = canvas.Canvas(temp_file_name, pagesize=A5)
    width, height = A5

    # 1. Логотип
    if os.path.exists(LOGO_IMAGE):
        logo_width, logo_height = 100, 100
        logo_x = (width / 2) - (logo_width / 2)
        logo_y = height - logo_height - 30
        c.drawImage(LOGO_IMAGE, logo_x, logo_y, width=logo_width, height=logo_height, mask='auto')
        text_start_y = logo_y - 30
    else:
        text_start_y = height - 50

    # 2. Шапка
    c.setFont('ArialBold', 18)
    c.drawCentredString(width / 2, text_start_y, get_display("ועד הבית דובנבוים 8"))
    c.setFont('Arial', 11)
    c.drawCentredString(width / 2, text_start_y - 18, get_display(f"קבלה מספר: {receipt_num}"))
    
    if os.path.exists(MAKOR_IMAGE):
        c.drawImage(MAKOR_IMAGE, width - 130, text_start_y - 15, width=100, height=55, mask='auto')

    # 3. Данные
    c.setFont('Arial', 13)
    right_margin = width - 40
    line_spacing = 30
    current_y = text_start_y - 60
    
    c.drawRightString(right_margin, current_y, get_display(f"תאריך: {date_val}"))
    current_y -= line_spacing
    c.drawRightString(right_margin, current_y, get_display(f"דירה: {appt}"))
    current_y -= line_spacing
    c.drawRightString(right_margin, current_y, get_display(f"התקבל מ: {last_name}"))
    current_y -= line_spacing
    c.drawRightString(right_margin, current_y, get_display(f"סכום ששולם: {amount} ₪"))
    current_y -= line_spacing
    if breakdown:
        # Несколько строк «категория: сумма» — сжимаем интервал, чтобы всё поместилось над подвалом
        n_extra = len(breakdown) + 1
        small = max(14, min(line_spacing, (current_y - 215) / n_extra))
        c.drawRightString(right_margin, current_y, get_display("עבור:"))
        current_y -= small
        c.setFont('Arial', 10)
        for name, part in breakdown:
            c.drawRightString(right_margin - 10, current_y, get_display(f"{name}: {part:g} ₪"))
            current_y -= small
        c.setFont('Arial', 13)
    else:
        c.drawRightString(right_margin, current_y, get_display(f"עבור תקופה: {period}"))
        current_y -= line_spacing
    c.drawRightString(right_margin, current_y, get_display(f"תשלום באמצעות: {method}"))
    
    # 4. Подвал
    current_y -= 40
    c.setFont('Arial', 11)
    c.drawCentredString(width / 2, current_y, get_display("תודה רבה על התשלום!"))
    c.drawCentredString(width / 2, current_y - 15, get_display("נציגות ועד הבית"))
    
    # 5. Печать
    if os.path.exists(STAMP_IMAGE):
        c.drawImage(STAMP_IMAGE, 30, 30, width=180, height=83, mask='auto')

    c.showPage()
    c.save()

    # --- Подписание сертификатом (PyHanko) ---
    if os.path.exists(KEY_FILE_P12):
        signer = signers.SimpleSigner.load_pkcs12(
            pfx_file=KEY_FILE_P12,
            passphrase=KEY_PASSWORD.encode('utf-8')
        )
        with open(temp_file_name, 'rb') as inf:
            w = IncrementalPdfFileWriter(inf)
            fields.append_signature_field(w, sig_field_spec=fields.SigFieldSpec(sig_field_name='Signature1'))
            with open(final_file_name, 'wb') as outf:
                signers.sign_pdf(w, signers.PdfSignatureMetadata(field_name='Signature1'), signer=signer, output=outf)
        os.remove(temp_file_name)
    else:
        # Если ключа нет, просто переименовываем временный файл в финальный
        if os.path.exists(final_file_name):
            os.remove(final_file_name)
        os.rename(temp_file_name, final_file_name)

    return final_file_name, receipt_num