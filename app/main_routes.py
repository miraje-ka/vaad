from flask import Blueprint, render_template, redirect, request, session, url_for
from flask_login import login_required, current_user
from app.translations import _

main_bp = Blueprint('main', __name__)

@main_bp.route('/')
@login_required
def index():
    role = _('role_admin') if current_user.is_admin else _('role_user')
    msg = _('hello_user_role').format(current_user.username, role)
    if current_user.is_admin:
        msg += ' <br><a href="/admin">' + _('go_to_admin_panel') + '</a>'
    return render_template('index.html')

@main_bp.route('/set-language/<lang>')
def set_language(lang):
    if lang in ['he', 'en', 'ru']:
        session['lang'] = lang
    return redirect(request.referrer or url_for('main.index'))