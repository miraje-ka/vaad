from flask_login import UserMixin
from app import db
from datetime import date

# Вспомогательная таблица для связи квартир и владельцев
apartment_owners = db.Table('apartment_owners',
    db.Column('apartment_id', db.Integer, db.ForeignKey('apartment.id'), primary_key=True),
    db.Column('user_id', db.Integer, db.ForeignKey('user.id'), primary_key=True)
)

# Вспомогательная таблица для связи квартир и жильцов
apartment_residents = db.Table('apartment_residents',
    db.Column('apartment_id', db.Integer, db.ForeignKey('apartment.id'), primary_key=True),
    db.Column('user_id', db.Integer, db.ForeignKey('user.id'), primary_key=True)
)

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(150), unique=True, nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=True)
    is_admin = db.Column(db.Boolean, default=False)
    phone_number = db.Column(db.String(50), nullable=True)

class Apartment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(50), nullable=False)
    area = db.Column(db.Integer, nullable=False)
    is_rented = db.Column(db.Boolean, default=False)
    
    # Связи Many-to-Many с объектами User
    owners = db.relationship('User', secondary=apartment_owners, lazy='subquery',
                             backref=db.backref('owned_apartments', lazy=True))
    residents = db.relationship('User', secondary=apartment_residents, lazy='subquery',
                                backref=db.backref('rented_apartments', lazy=True))
    payment_requests = db.relationship('PaymentRequest', backref='apartment', lazy=True, cascade="all, delete-orphan")

    @property
    def free_balance(self):
        """Свободный баланс: сумма платежей квартиры, не привязанных ни к одному запросу."""
        return round(sum(p.amount for p in self.payments if p.payment_request_id is None), 2)

class Payment(db.Model):
    __tablename__ = 'payment'
    id = db.Column(db.Integer, primary_key=True)
    # Запрос может быть удалён — платёж при этом остаётся привязанным к квартире
    payment_request_id = db.Column(db.Integer, db.ForeignKey('payment_request.id'), nullable=True)
    apartment_id = db.Column(db.Integer, db.ForeignKey('apartment.id'), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey('payment_category.id'), nullable=True)
    amount = db.Column(db.Float, nullable=False)
    date = db.Column(db.Date, nullable=False, default=date.today)
    receipt_number = db.Column(db.String(100), nullable=True)         # Номер квитанции
    # Части одного реального платежа (разделённого между запросами/балансом) имеют общий group_id
    # и попадают в одну квитанцию
    group_id = db.Column(db.Integer, nullable=True, index=True)

    apartment = db.relationship('Apartment', backref=db.backref('payments', lazy=True))
    category = db.relationship('PaymentCategory', backref=db.backref('payments', lazy=True))

class PaymentRequest(db.Model):
    
    id = db.Column(db.Integer, primary_key=True)
    apartment_id = db.Column(db.Integer, db.ForeignKey('apartment.id'), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey('payment_category.id'), nullable=False)
    amount = db.Column(db.Float, nullable=False)                  # Сумма запроса
    deadline = db.Column(db.Date, nullable=False)                 # Дедлайн оплаты
    is_paid = db.Column(db.Boolean, default=False)                # Флаг "оплачено"
    discount_amount = db.Column(db.Float, nullable=False, default=0, server_default='0')  # Скидка в шекелях
    discount_description = db.Column(db.String(500), nullable=True)                       # За что скидка

    payments = db.relationship(
        'Payment', 
        backref='request', 
        lazy=True, 
        cascade="save-update, merge",  # при удалении запроса платежи сохраняются (payment_request_id -> NULL)
        foreign_keys='Payment.payment_request_id'
    )

    @property
    def amount_due(self):
        """Сумма к оплате с учётом скидки."""
        return round(self.amount - (self.discount_amount or 0), 2)

    @property
    def amount_paid(self):
        return round(sum(p.amount for p in self.payments), 2)

    @property
    def payment_dates(self):
        """Даты фактических платежей по этому запросу (по возрастанию)."""
        return sorted(p.date for p in self.payments if p.date)

class PaymentCategory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False, unique=True)  # Название категории (например, "Взнос за капремонт")
    
    # Связь с запросами (чтобы при удалении категории запросы не падали, сделаем nullable=True или cascade)
    payment_requests = db.relationship('PaymentRequest', backref='category', lazy=True)

    def __repr__(self):
        return self.name