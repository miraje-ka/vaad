from sqlalchemy import func
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from flask_login import login_required, current_user
from werkzeug.security import generate_password_hash
from datetime import datetime
from app import db
from app.models import User, Apartment, Payment, PaymentRequest, PaymentCategory
from app.utils.receipt_generator import generate_receipt_for_payment, receipt_file_name
from app.translations import _
import os

admin_bp = Blueprint('admin', __name__)

def _next_url(default_endpoint):
    """Куда вернуться после действия: параметр ?next (только локальный путь) или страница по умолчанию."""
    nxt = request.values.get('next', '')
    if nxt.startswith('/') and not nxt.startswith('//'):
        return nxt
    return url_for(default_endpoint)

def _next_receipt_number():
    """Следующий номер квитанции: максимальный шестизначный номер + 1 (None, если номеров ещё нет)."""
    nums = [int(n) for (n,) in db.session.query(Payment.receipt_number)
            .filter(Payment.receipt_number.isnot(None)).distinct()
            if n.strip().isdigit() and len(n.strip()) == 6]
    return str(max(nums) + 1).zfill(6) if nums else None

def _parse_discount(amount):
    """Скидка из формы: (сумма, описание). Бросает ValueError, если скидка некорректна."""
    raw = (request.form.get('discount_amount') or '').strip()
    discount = float(raw) if raw else 0.0
    if discount < 0 or discount >= amount:
        raise ValueError('discount')
    description = (request.form.get('discount_description') or '').strip() or None
    return (round(discount, 2), description if discount > 0 else None)

def _link_group(*payments):
    """Объединить части одного платежа в группу (общая квитанция)."""
    db.session.flush()
    gid = next((p.group_id for p in payments if p.group_id), None) or payments[0].id
    for p in payments:
        p.group_id = gid

def _free_payments(apartment_id):
    """Свободные платежи квартиры (не привязаны к запросу), старые первыми."""
    return Payment.query.filter(Payment.apartment_id == apartment_id,
                                Payment.payment_request_id.is_(None)) \
                        .order_by(Payment.date, Payment.id).all()

def _apply_free_balance(req, payments=None):
    """Зачесть свободные платежи квартиры в запрос (не больше остатка по запросу).
    Если платёж больше нужной суммы, он делится: часть уходит в запрос, остаток остаётся свободным.
    Возвращает зачтённую сумму."""
    need = round(req.amount_due - req.amount_paid, 2)
    applied = 0.0
    if payments is None:
        payments = _free_payments(req.apartment_id)
    for p in payments:
        if need <= 0:
            break
        take = round(min(p.amount, need), 2)
        if take >= p.amount:
            p.request = req
            p.category_id = req.category_id
        else:
            piece = Payment(request=req, apartment_id=p.apartment_id, category_id=req.category_id,
                            amount=take, date=p.date, receipt_number=p.receipt_number)
            db.session.add(piece)
            p.amount = round(p.amount - take, 2)
            _link_group(p, piece)
        need = round(need - take, 2)
        applied = round(applied + take, 2)
    db.session.flush()
    _refresh_paid(req)
    return applied

def _spill_excess(req):
    """Если по запросу оплачено больше, чем нужно, излишек переводится в свободный баланс квартиры.
    Возвращает сумму излишка."""
    excess = round(req.amount_paid - req.amount_due, 2)
    moved = max(excess, 0.0)
    for p in sorted(req.payments, key=lambda x: (x.date, x.id), reverse=True):
        if excess <= 0:
            break
        cut = round(min(p.amount, excess), 2)
        if cut >= p.amount:
            p.request = None
            p.category_id = None
        else:
            piece = Payment(request=None, apartment_id=p.apartment_id, category_id=None,
                            amount=cut, date=p.date, receipt_number=p.receipt_number)
            db.session.add(piece)
            p.amount = round(p.amount - cut, 2)
            _link_group(p, piece)
        excess = round(excess - cut, 2)
    db.session.flush()
    return moved

def _refresh_paid(req):
    """Пересчитать флаг «оплачено» у запроса после изменения/удаления платежей."""
    if req is not None:
        req.is_paid = req.amount_paid >= req.amount_due

# Проверка прав админа для каждого запроса в этом блюпринте
@admin_bp.before_request
@login_required
def check_admin():
    if not current_user.is_admin:
        return _('access_denied_admin'), 403

@admin_bp.route('/')
def dashboard():
    recent_users = User.query.limit(5).all()
    apartments = Apartment.query.order_by(Apartment.number.asc()).all()
    recent_payments = PaymentRequest.query.limit(5).all() # Берем последние платежные запросы
    
    return render_template('admin_dashboard.html', 
                           recent_users=recent_users, 
                           apartments=apartments, 
                           recent_payments=recent_payments)
# --- Пользователи ---
@admin_bp.route('/users')
def users_list():
    sort = request.args.get('sort', 'id')
    direction = 'desc' if request.args.get('dir') == 'desc' else 'asc'
    columns = {'id': User.id, 'username': func.lower(User.username), 'email': func.lower(User.email)}
    col = columns.get(sort, User.id)
    if sort not in columns:
        sort = 'id'
    users = User.query.order_by(col.desc() if direction == 'desc' else col.asc()).all()
    return render_template('admin_users.html', users=users, sort=sort, dir=direction)

@admin_bp.route('/users/new', methods=['GET', 'POST'])
def user_create():
    if request.method == 'POST':
        username = request.form.get('username')
        email = request.form.get('email') # Обязательное поле
        password = request.form.get('password')
        is_admin = True if request.form.get('is_admin') == 'on' else False
        
        if not email:
            flash(_('email_required'))
            return redirect(url_for('admin.user_create', next=request.values.get('next')))
            
        if User.query.filter_by(username=username).first():
            flash(_('user_exists'))
            return redirect(url_for('admin.user_create', next=request.values.get('next')))
            
        if User.query.filter_by(email=email).first():
            flash(_('email_exists'))
            return redirect(url_for('admin.user_create', next=request.values.get('next')))
        
        hashed_pw = generate_password_hash(password) if password else None
        new_user = User(username=username, email=email, password_hash=hashed_pw, is_admin=is_admin,
                        phone_number=request.form.get('phone_number'))
        db.session.add(new_user)
        db.session.commit()
        flash(_('user_created'))
        return redirect(_next_url('admin.users_list'))
        
    return render_template('admin_user_form.html', user=None)


@admin_bp.route('/users/edit/<int:id>', methods=['GET', 'POST'])
def user_edit(id):
    user = User.query.get_or_404(id)
    if request.method == 'POST':
        user.username = request.form.get('username')
        email = request.form.get('email')
        
        if not email:
            flash(_('email_required'))
            return redirect(url_for('admin.user_edit', id=id, next=request.values.get('next')))
            
        user.email = email
        user.phone_number = request.form.get('phone_number')
        user.is_admin = True if request.form.get('is_admin') == 'on' else False
        
        password = request.form.get('password')
        if password:
            user.password_hash = generate_password_hash(password)
            
        db.session.commit()
        flash(_('user_updated'))
        return redirect(_next_url('admin.users_list'))
        
    return render_template('admin_user_form.html', user=user)

@admin_bp.route('/users/delete/<int:id>', methods=['POST'])
def user_delete(id):
    user = User.query.get_or_404(id)
    if user.id == current_user.id:
        flash(_('cannot_delete_self'))
        return redirect(_next_url('admin.users_list'))
        
    db.session.delete(user)
    db.session.commit()
    flash(_('user_deleted'))
    return redirect(_next_url('admin.users_list'))

# --- Квартиры ---
@admin_bp.route('/apartments')
@login_required
def apartments_list():
    sort = request.args.get('sort', 'number')
    direction = 'desc' if request.args.get('dir') == 'desc' else 'asc'

    def number_key(a):
        # Числовые номера сортируются по значению (2 < 10), остальные — как текст после них
        n = (a.number or '').strip()
        return (0, int(n), '') if n.isdigit() else (1, 0, n.lower())

    keys = {
        'number': number_key,
        'area': lambda a: a.area or 0,
        'owners': lambda a: (not a.owners, ', '.join(sorted(o.username.lower() for o in a.owners))),
    }
    if sort not in keys:
        sort = 'number'
    apartments = sorted(Apartment.query.all(), key=keys[sort], reverse=(direction == 'desc'))
    return render_template('admin_apartments.html', apartments=apartments, sort=sort, dir=direction)

@admin_bp.route('/apartments/<int:id>')
@login_required
def apartment_detail(id):
    apt = Apartment.query.get_or_404(id)
    requests = PaymentRequest.query.filter_by(apartment_id=id).order_by(PaymentRequest.deadline.desc()).all()
    payments = Payment.query.filter_by(apartment_id=id).order_by(Payment.date.desc(), Payment.id.desc()).all()
    return render_template('apartment_detail.html', apt=apt, requests=requests, payments=payments)

@admin_bp.route('/apartments/new', methods=['GET', 'POST'])
def apartment_create():
    if request.method == 'POST':
        number = request.form.get('number')
        area = int(request.form.get('area', 0))
        is_rented = True if request.form.get('is_rented') == 'on' else False
        
        # Получаем списки ID выбранных пользователей из формы
        owner_ids = request.form.getlist('owners')
        owners = User.query.filter(User.id.in_(owner_ids)).all()

        if is_rented:
            resident_ids = request.form.getlist('residents')
            residents = User.query.filter(User.id.in_(resident_ids)).all()
        else:
            residents = owners  # Если не сдается, жильцы = хозяева
            
        apt = Apartment(number=number, area=area, is_rented=is_rented, owners=owners, residents=residents)
        db.session.add(apt)
        db.session.commit()
        flash(_('apartment_added'))
        return redirect(_next_url('admin.apartments_list'))
        
    users = User.query.all()
    return render_template('apartment_form.html', apartment=None, users=users)

@admin_bp.route('/apartments/edit/<int:id>', methods=['GET', 'POST'])
def apartment_edit(id):
    apt = Apartment.query.get_or_404(id)
    if request.method == 'POST':
        apt.number = request.form.get('number')
        apt.area = int(request.form.get('area', 0))
        apt.is_rented = True if request.form.get('is_rented') == 'on' else False

        owner_ids = request.form.getlist('owners')
        apt.owners = User.query.filter(User.id.in_(owner_ids)).all()
        
        if apt.is_rented:
            resident_ids = request.form.getlist('residents')
            apt.residents = User.query.filter(User.id.in_(resident_ids)).all()
        else:
            apt.residents = apt.owners

        db.session.commit()
        flash(_('apartment_updated'))
        return redirect(_next_url('admin.apartments_list'))
        
    users = User.query.all()
    return render_template('apartment_form.html', apartment=apt, users=users)

@admin_bp.route('/apartments/delete/<int:id>', methods=['POST'])
def apartment_delete(id):
    apt = Apartment.query.get_or_404(id)
    db.session.delete(apt)
    db.session.commit()
    flash(_('apartment_deleted'))
    return redirect(_next_url('admin.apartments_list'))

# --- УПРАВЛЕНИЕ ПЛАТЕЖНЫМИ ЗАПРОСАМИ ---

# 1. Список запросов на платежи 
@admin_bp.route('/payment-requests')
def payment_requests_list():
    requests = PaymentRequest.query.all()
    return render_template('admin_payment_requests.html', requests=requests)

# 2. Список фактических платежей/транзакций
@admin_bp.route('/payments')
def payments_list():
    # Вытягиваем все реальные платежи, сортируем по дате (сначала свежие)
    direction = 'asc' if request.args.get('dir') == 'asc' else 'desc'
    order = Payment.date.asc() if direction == 'asc' else Payment.date.desc()
    payments = Payment.query.order_by(order, Payment.id.asc() if direction == 'asc' else Payment.id.desc()).all()
    return render_template('admin_payments.html', payments=payments, sort='date', dir=direction)

@admin_bp.route('/payments/new', methods=['GET', 'POST'])
def payment_request_create():
    if request.method == 'POST':
        apartment_id = request.form.get('apartment_id')
        category_id = request.form.get('category_id')
        amount = float(request.form.get('amount', 0))
        deadline_str = request.form.get('deadline')
        deadline = datetime.strptime(deadline_str, '%Y-%m-%d').date() if deadline_str else datetime.today().date()
        try:
            discount, discount_description = _parse_discount(amount)
        except ValueError:
            flash(_('invalid_discount'), "error")
            return redirect(url_for('admin.payment_request_create', next=request.values.get('next')))

        req = PaymentRequest(
            apartment_id=apartment_id, 
            category_id=category_id, 
            amount=amount, 
            deadline=deadline,
            discount_amount=discount,
            discount_description=discount_description
        )
        db.session.add(req)

        # Привязываем выбранные «осиротевшие» платежи этой же квартиры
        attach_ids = request.form.getlist('attach_payment_ids', type=int)
        if attach_ids:
            orphans = Payment.query.filter(
                Payment.id.in_(attach_ids),
                Payment.payment_request_id.is_(None),
                Payment.apartment_id == int(apartment_id),
            ).all()
            db.session.flush()
            _apply_free_balance(req, orphans)  # излишек остаётся свободным балансом квартиры

        db.session.commit()
        flash(_('payment_request_created'))
        return redirect(_next_url('admin.payment_requests_list'))
        
    apartments = Apartment.query.order_by(Apartment.number.asc()).all()
    categories = PaymentCategory.query.all()
    orphan_payments = Payment.query.filter(Payment.payment_request_id.is_(None)).order_by(Payment.date).all()
    return render_template('payment_request_form.html', apartments=apartments, categories=categories,
                           orphan_payments=orphan_payments)

@admin_bp.route('/payment-requests/bulk', methods=['GET', 'POST'])
def payment_request_bulk_create():
    apartments = Apartment.query.all()
    categories = PaymentCategory.query.all()
    if request.method == 'POST':
        try:
            amount = float(request.form.get('amount'))
            category_id = int(request.form.get('category_id'))
            deadline = datetime.strptime(request.form.get('deadline'), '%Y-%m-%d').date()
        except (ValueError, TypeError):
            flash(_('invalid_amount'), "error")
            return redirect(url_for('admin.payment_request_bulk_create', next=request.values.get('next')))
        if amount <= 0:
            flash(_('amount_must_be_positive'), "error")
            return redirect(url_for('admin.payment_request_bulk_create', next=request.values.get('next')))
        if not apartments:
            flash(_('no_apartments_for_bulk'), "error")
            return redirect(url_for('admin.payment_request_bulk_create', next=request.values.get('next')))

        PaymentCategory.query.get_or_404(category_id)
        for apt in apartments:
            db.session.add(PaymentRequest(apartment_id=apt.id, category_id=category_id,
                                          amount=amount, deadline=deadline))
        db.session.commit()
        flash(_('bulk_requests_created').format(len(apartments)), "success")
        return redirect(_next_url('admin.payment_requests_list'))

    return render_template('payment_request_bulk_form.html', categories=categories, apartments_count=len(apartments))

@admin_bp.route('/payment-requests/edit/<int:id>', methods=['GET', 'POST'])
def payment_request_edit(id):
    req = PaymentRequest.query.get_or_404(id)
    if request.method == 'POST':
        try:
            amount = float(request.form.get('amount', 0))
        except (ValueError, TypeError):
            flash(_('invalid_amount'), "error")
            return redirect(url_for('admin.payment_request_edit', id=id, next=request.values.get('next')))
        if amount <= 0:
            flash(_('amount_must_be_positive'), "error")
            return redirect(url_for('admin.payment_request_edit', id=id, next=request.values.get('next')))

        try:
            discount, discount_description = _parse_discount(amount)
        except ValueError:
            flash(_('invalid_discount'), "error")
            return redirect(url_for('admin.payment_request_edit', id=id, next=request.values.get('next')))

        deadline_str = request.form.get('deadline')
        req.discount_amount = discount
        req.discount_description = discount_description
        req.apartment_id = request.form.get('apartment_id', type=int)
        req.category_id = request.form.get('category_id', type=int)
        req.amount = amount
        if deadline_str:
            req.deadline = datetime.strptime(deadline_str, '%Y-%m-%d').date()
        # Сумма могла измениться — пересчитываем статус «оплачено»
        # Платежи следуют за запросом, если его перепривязали к другой квартире/категории
        for p in req.payments:
            p.apartment_id = req.apartment_id
            p.category_id = req.category_id
        db.session.flush()
        moved = _spill_excess(req)
        _refresh_paid(req)
        db.session.commit()
        flash(_('payment_request_updated'))
        if moved > 0:
            flash(_('excess_moved_to_balance').format(moved), "success")
        return redirect(_next_url('admin.payment_requests_list'))

    apartments = Apartment.query.order_by(Apartment.number.asc()).all()
    categories = PaymentCategory.query.all()
    return render_template('payment_request_form.html', req=req, apartments=apartments, categories=categories)

@admin_bp.route('/payments/pay/<int:id>', methods=['GET', 'POST'])
@login_required

def payment_pay(id):
    if not current_user.is_admin:
        flash(_('access_denied'), "error")
        return redirect(url_for('main.index'))

    req = PaymentRequest.query.get_or_404(id)
    
    # Считаем, сколько уже было оплачено по этому запросу раніше
    total_paid = sum(p.amount for p in req.payments)
    remaining_amount = round(req.amount_due - total_paid, 2)

    if request.method == 'POST':
        try:
            paid_amount = float(request.form.get('amount'))
            receipt_number = request.form.get('receipt_number') or None
            date_str = request.form.get('date')
            payment_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else datetime.today().date()
        except (ValueError, TypeError):
            flash(_('invalid_amount'), "error")
            return redirect(url_for('admin.payment_pay', id=id, next=request.values.get('next')))

        if paid_amount <= 0:
            flash(_('amount_must_be_positive'), "error")
            return redirect(url_for('admin.payment_pay', id=id, next=request.values.get('next')))

        # Часть платежа в пределах остатка идёт на этот запрос, излишек — в свободный баланс квартиры
        remaining = max(round(req.amount_due - req.amount_paid, 2), 0.0)
        applied = round(min(paid_amount, remaining), 2)
        extra = round(paid_amount - applied, 2)
        pieces = []
        if applied > 0:
            pieces.append(Payment(request=req, apartment_id=req.apartment_id, category_id=req.category_id,
                                  amount=applied, date=payment_date, receipt_number=receipt_number))
        if extra > 0:
            pieces.append(Payment(request=None, apartment_id=req.apartment_id, category_id=None,
                                  amount=extra, date=payment_date, receipt_number=receipt_number))
        db.session.add_all(pieces)
        if len(pieces) > 1:
            _link_group(*pieces)  # одна квитанция на весь платёж
        db.session.flush()
        _refresh_paid(req)
        db.session.commit()

        if extra > 0:
            flash(_('payment_registered_with_balance').format(applied, extra), "success")
        else:
            flash(_('payment_registered').format(paid_amount), "success")
        return redirect(_next_url('admin.payments_list'))

    next_receipt = _next_receipt_number() or ''
    return render_template('payment_pay_form.html', req=req, remaining_amount=remaining_amount,
                           today=datetime.today().date(), next_receipt=next_receipt)

@admin_bp.route('/payment-requests/<int:id>/apply-balance', methods=['POST'])
@login_required
def payment_request_apply_balance(id):
    req = PaymentRequest.query.get_or_404(id)
    applied = _apply_free_balance(req)
    db.session.commit()
    if applied > 0:
        flash(_('balance_applied').format(applied), "success")
    else:
        flash(_('nothing_to_apply'), "error")
    return redirect(_next_url('admin.payment_requests_list'))

@admin_bp.route('/payments/delete/<int:id>', methods=['POST'])
def payment_request_delete(id):
    req = PaymentRequest.query.get_or_404(id)
    db.session.delete(req)
    db.session.commit()
    flash(_('payment_request_deleted'))
    return redirect(_next_url('admin.payment_requests_list'))

@admin_bp.route('/payments/edit/<int:id>', methods=['GET', 'POST'])
@login_required
def payment_edit(id):
    payment = Payment.query.get_or_404(id)
    if request.method == 'POST':
        try:
            amount = float(request.form.get('amount'))
            date_str = request.form.get('date')
            payment_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else payment.date
        except (ValueError, TypeError):
            flash(_('invalid_amount'), "error")
            return redirect(url_for('admin.payment_edit', id=id, next=request.values.get('next')))
        if amount <= 0:
            flash(_('amount_must_be_positive'), "error")
            return redirect(url_for('admin.payment_edit', id=id, next=request.values.get('next')))

        payment.amount = amount
        payment.date = payment_date
        payment.receipt_number = request.form.get('receipt_number') or None
        moved = 0.0
        if payment.request is not None:
            db.session.flush()
            moved = _spill_excess(payment.request)
            _refresh_paid(payment.request)
        db.session.commit()
        flash(_('payment_updated'))
        if moved > 0:
            flash(_('excess_moved_to_balance').format(moved), "success")
        return redirect(_next_url('admin.payments_list'))

    return render_template('payment_edit_form.html', payment=payment)

@admin_bp.route('/payments/remove/<int:id>', methods=['POST'])
@login_required
def payment_delete(id):
    payment = Payment.query.get_or_404(id)
    req = payment.request
    db.session.delete(payment)
    db.session.flush()
    _refresh_paid(req)
    db.session.commit()
    flash(_('payment_deleted'))
    return redirect(_next_url('admin.payments_list'))

# 1. Список и создание категорий на одной странице (очень удобно)
@admin_bp.route('/payment-categories', methods=['GET', 'POST'])
def payment_categories():
    if request.method == 'POST':
        name = request.form.get('name')
        if name:
            existing = PaymentCategory.query.filter_by(name=name).first()
            if existing:
                flash(_('category_exists'), "error")
            else:
                new_cat = PaymentCategory(name=name)
                db.session.add(new_cat)
                db.session.commit()
                flash(_('category_added'), "success")
        return redirect(_next_url('admin.payment_categories'))
        
    categories = PaymentCategory.query.all()
    return render_template('admin_payment_categories.html', categories=categories)

# 2. Удаление категории
@admin_bp.route('/payment-categories/delete/<int:id>', methods=['POST'])
def payment_category_delete(id): 
    cat = PaymentCategory.query.get_or_404(id)
    db.session.delete(cat)
    db.session.commit()
    flash(_('category_deleted'), "success")
    return redirect(_next_url('admin.payment_categories'))


@admin_bp.route('/payments/generate-receipt/<int:id>')
def generate_receipt(id):
    payment = Payment.query.get_or_404(id)

    BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    OUTPUT_DIR = os.path.join(BASE_DIR, 'Receipts')

    try:
        # Части одного платежа (разделённого между запросами и балансом) — одна квитанция
        if payment.group_id:
            group = Payment.query.filter_by(group_id=payment.group_id).order_by(Payment.id).all()
        else:
            group = [payment]

        # Старые автономера «REC-…» не переиспользуем — заменяем их на следующий шестизначный номер
        receipt_num = next((p.receipt_number for p in group
                            if p.receipt_number and not p.receipt_number.startswith('REC-')), None) \
            or _next_receipt_number() or '000001'
        appt = str(payment.apartment.number) if payment.apartment else "—"
        existing = os.path.join(OUTPUT_DIR, receipt_file_name(receipt_num, appt, payment.date))
        if all(p.receipt_number == receipt_num for p in group) and os.path.exists(existing):
            return send_file(existing, as_attachment=True)

        # Квитанции ещё нет — генерируем одну на всю группу и сохраняем общий номер
        pdf_path, receipt_num = generate_receipt_for_payment(payment, group=group, receipt_num=receipt_num)
        for p in group:
            p.receipt_number = receipt_num
        db.session.commit()

        return send_file(pdf_path, as_attachment=True)

    except Exception as e:
        flash(_('receipt_error').format(str(e)), "error")
        return redirect(_next_url('admin.payments_list'))
