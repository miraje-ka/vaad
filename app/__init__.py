import os
from flask import Flask, request, session
from flask_babel import Babel
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import MetaData  # <--- Импортируем MetaData
from flask_login import LoginManager
from flask_migrate import Migrate
from authlib.integrations.flask_client import OAuth
from dotenv import load_dotenv
from app.translations import _

# Загружаем переменные из файла .env
load_dotenv()

babel = Babel()

naming_convention = {
    "ix": 'ix_%(column_0_label)s',
    "uq": 'uq_%(table_name)s_%(column_0_name)s',
    "ck": 'ck_%(table_name)s_%(constraint_name)s',
    "fk": 'fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s',
    "pk": 'pk_%(table_name)s'
}

db = SQLAlchemy(metadata=MetaData(naming_convention=naming_convention))
login_manager = LoginManager()
login_manager.login_view = 'auth.login'
login_manager.login_message = 'please_login'
login_manager.localize_callback = _

oauth = OAuth()
migrate = Migrate()  # <--- Создаем экземпляр

def get_locale():
    # 1. Проверяем, не выбрал ли пользователь язык вручную и не сохранил ли в сессию
    if 'lang' in session:
        return session['lang']
    
    # 2. Иначе берем язык из настроек браузера (по умолчанию 'he' — иврит или 'en')
    return request.accept_languages.best_match(['he', 'en', 'ru']) or 'he'


def create_app():
    app = Flask(__name__)
    app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'super-secret-key-change-me')
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///vaad.db'
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.jinja_env.cache = None
    # Инициализируем Babel, передавая функцию определения языка
    babel.init_app(app, locale_selector=get_locale)

    db.init_app(app)
    login_manager.init_app(app)
    oauth.init_app(app)
    migrate.init_app(app, db)  # <--- Инициализируем миграции с приложением

    oauth.register(
        name='google',
        client_id=os.environ.get('GOOGLE_CLIENT_ID', 'YOUR_GOOGLE_CLIENT_ID'),
        client_secret=os.environ.get('GOOGLE_CLIENT_SECRET', 'YOUR_GOOGLE_CLIENT_SECRET'),
        server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid email profile'}
    )

    # Регистрация блюпринтов
    from app.main_routes import main_bp
    from app.auth_routes import auth_bp
    from app.admin_routes import admin_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(admin_bp, url_prefix='/admin') # Все маршруты админки автоматически получат префикс /admin

    # Загрузчик пользователя для Flask-Login
    from app.models import User
    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    # Создание БД и админа по умолчанию
    # Схема БД управляется миграциями: flask db upgrade
    with app.app_context():
        from sqlalchemy import inspect
        from werkzeug.security import generate_password_hash
        # Если таблиц ещё нет (чистая БД) — сначала выполните `flask db upgrade`
        if inspect(db.engine).has_table('user') and not db.session.query(User.id).filter_by(username='admin').first():
            admin_user = User(
                username='admin',
                email='admin@example.com',
                password_hash=generate_password_hash('secret123'),
                is_admin=True
            )
            db.session.add(admin_user)
            db.session.commit()
    @app.context_processor
    def inject_globals():
        return {'_': _, 'current_lang': session.get('lang', 'he')}
    return app

