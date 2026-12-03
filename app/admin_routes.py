from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from flask_login import login_required, current_user
from werkzeug.security import generate_password_hash
from datetime import datetime
from app import db
from app.models import User, Apartment, Payment, PaymentRequest, PaymentCategory
from app.utils.receipt_generator import generate_receipt_for_payment
from app.translations import _
import os

admin_bp = Blueprint('admin', __name__)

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
    users = User.query.order_by(User.id).all()
    return render_template('admin_users.html', users=users)

@admin_bp.route('/users/new', methods=['GET', 'POST'])
def user_create():
    if request.method == 'POST':
        username = request.form.get('username')
        email = request.form.get('email') # Обязательное поле
        password = request.form.get('password')
        is_admin = True if request.form.get('is_admin') == 'on' else False
        
        if not email:
            flash(_('email_required'))
            return redirect(url_for('admin.user_create'))
            
        if User.query.filter_by(username=username).first():
            flash(_('user_exists'))
            return redirect(url_for('admin.user_create'))
            
        if User.query.filter_by(email=email).first():
            flash(_('email_exists'))
            return redirect(url_for('admin.user_create'))
        
        hashed_pw = generate_password_hash(password) if password else None
        new_user = User(username=username, email=email, password_hash=hashed_pw, is_admin=is_admin,
                        phone_number=request.form.get('phone_number'))
        db.session.add(new_user)
        db.session.commit()
        flash(_('user_created'))
        return redirect(url_for('admin.users_list'))
        
    return render_template('admin_user_form.html', user=None)


@admin_bp.route('/users/edit/<int:id>', methods=['GET', 'POST'])
def user_edit(id):
    user = User.query.get_or_404(id)
    if request.method == 'POST':
        user.username = request.form.get('username')
        email = request.form.get('email')
        
        if not email:
            flash(_('email_required'))
            return redirect(url_for('admin.user_edit', id=id))
            
        user.email = email
        user.phone_number = request.form.get('phone_number')
        user.is_admin = True if request.form.get('is_admin') == 'on' else False
        
        password = request.form.get('password')
        if password:
            user.password_hash = generate_password_hash(password)
            
        db.session.commit()
        flash(_('user_updated'))
        return redirect(url_for('admin.users_list'))
        
    return render_template('admin_user_form.html', user=user)

@admin_bp.route('/users/delete/<int:id>', methods=['POST'])
def user_delete(id):
    user = User.query.get_or_404(id)
    if user.id == current_user.id:
        flash(_('cannot_delete_self'))
        return redirect(url_for('admin.users_list'))
        
    db.session.delete(user)
    db.session.commit()
    flash(_('user_deleted'))
    return redirect(url_for('admin.users_list'))

# --- Квартиры ---
@admin_bp.route('/apartments')
@login_required
def apartments_list():
    apartments = Apartment.query.order_by(Apartment.number.asc()).all()
    return render_template('admin_apartments.html', apartments=apartments)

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
        return redirect(url_for('admin.apartments_list'))
        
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
        return redirect(url_for('admin.apartments_list'))
        
    users = User.query.all()
    return render_template('apartment_form.html', apartment=apt, users=users)

@admin_bp.route('/apartments/delete/<int:id>', methods=['POST'])
def apartment_delete(id):
    apt = Apartment.query.get_or_404(id)
    db.session.delete(apt)
    db.session.commit()
    flash(_('apartment_deleted'))
    return redirect(url_for('admin.apartments_list'))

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
    payments = Payment.query.order_by(Payment.date.desc()).all()
    return render_template('admin_payments.html', payments=payments)

@admin_bp.route('/payments/new', methods=['GET', 'POST'])
def payment_request_create():
    if request.method == 'POST':
        apartment_id = request.form.get('apartment_id')
        category_id = request.form.get('category_id')
        amount = float(request.form.get('amount', 0))
        deadline_str = request.form.get('deadline')
        deadline = datetime.strptime(deadline_str, '%Y-%m-%d').date() if deadline_str else datetime.today().date()
        
        req = PaymentRequest(
            apartment_id=apartment_id, 
            category_id=category_id, 
            amount=amount, 
            deadline=deadline
        )
        db.session.add(req)
        db.session.commit()
        flash(_('payment_request_created'))
        return redirect(url_for('admin.payment_requests_list'))
        
    apartments = Apartment.query.order_by(Apartment.number.asc()).all()
    categories = PaymentCategory.query.all()
    return render_template('payment_request_form.html', apartments=apartments, categories=categories)

@admin_bp.route('/payments/pay/<int:id>', methods=['GET', 'POST'])
@login_required

def payment_pay(id):
    if not current_user.is_admin:
        flash(_('access_denied'), "error")
        return redirect(url_for('main.index'))

    req = PaymentRequest.query.get_or_404(id)
    
    # Считаем, сколько уже было оплачено по этому запросу раніше
    total_paid = sum(p.amount for p in req.payments)
    remaining_amount = round(req.amount - total_paid, 2)

    if request.method == 'POST':
        try:
            paid_amount = float(request.form.get('amount'))
            receipt_number = request.form.get('receipt_number') or None
        except (ValueError, TypeError):
            flash(_('invalid_amount'), "error")
            return redirect(url_for('admin.payment_pay', id=id))

        if paid_amount <= 0:
            flash(_('amount_must_be_positive'), "error")
            return redirect(url_for('admin.payment_pay', id=id))

        # Создаем фактическую транзакцию платежа
        new_payment = Payment(
            payment_request_id=req.id,
            amount=paid_amount,
            receipt_number=receipt_number
        )
        db.session.add(new_payment)
        db.session.commit()

        # Проверяем, покрыл ли этот (и прошлые) платежи общую сумму запроса
        current_total_paid = sum(p.amount for p in req.payments)
        if current_total_paid >= req.amount:
            req.is_paid = True
            db.session.commit()

        flash(_('payment_registered').format(paid_amount), "success")
        return redirect(url_for('admin.payments_list'))

    return render_template('payment_pay_form.html', req=req, remaining_amount=remaining_amount)

@admin_bp.route('/payments/delete/<int:id>', methods=['POST'])
def payment_request_delete(id):
    req = PaymentRequest.query.get_or_404(id)
    db.session.delete(req)
    db.session.commit()
    flash(_('payment_request_deleted'))
    return redirect(url_for('admin.payments_list'))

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
        return redirect(url_for('admin.payment_categories'))
        
    categories = PaymentCategory.query.all()
    return render_template('admin_payment_categories.html', categories=categories)

# 2. Удаление категории
@admin_bp.route('/payment-categories/delete/<int:id>', methods=['POST'])
def payment_category_delete(id): 
    cat = PaymentCategory.query.get_or_404(id)
    db.session.delete(cat)
    db.session.commit()
    flash(_('category_deleted'), "success")
    return redirect(url_for('admin.payment_categories'))


@admin_bp.route('/payments/generate-receipt/<int:id>')
def generate_receipt(id):
        
    payment = Payment.query.get_or_404(id)

    BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    OUTPUT_DIR = os.path.join(BASE_DIR, 'Receipts')

    try:
        # Проверяем, есть ли уже сохраненный номер и существует ли файл на диске
        # (Ищем файл, в названии которого есть номер квитанции или ID платежа)
        if payment.receipt_number:
            # Пытаемся найти существующий подписанный или обычный файл
            existing_files = [f for f in os.listdir(OUTPUT_DIR) if f.endswith('.pdf') and str(payment.id) in f or (payment.receipt_number in f)]
            if existing_files:
                pdf_path = os.path.join(OUTPUT_DIR, existing_files[0])
                return send_file(pdf_path, as_attachment=True)

        # Если квитанции еще нет — генерируем её с нуля
        pdf_path, receipt_num = generate_receipt_for_payment(payment)
        
        # Сохраняем номер квитанции в базу данных!
        payment.receipt_number = receipt_num
        db.session.commit()
        
        return send_file(pdf_path, as_attachment=True)
        
    except Exception as e:
        flash(_('receipt_error').format(str(e)), "error")
        return redirect(url_for('admin.payments_list'))