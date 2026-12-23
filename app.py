import os
import json
import random
import datetime
import time
import re
import hmac
import secrets
import urllib.parse
import unicodedata
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash, send_from_directory, session, abort, Response
from markupsafe import escape
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from functools import wraps
from recommendation_engine import recommend_products_for_plant, recommend_for_article

app = Flask(__name__)
_secret_key = os.environ.get('PLANTEONLINE_SECRET_KEY', '').strip()
if not _secret_key:
    raise RuntimeError(
        "PLANTEONLINE_SECRET_KEY environment variable is required. "
        "Refusing to start without a configured secret key."
    )
app.secret_key = _secret_key
# Trust 1 reverse-proxy hop (LiteSpeed/Apache/Cloudflare) for accurate client IP & scheme
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Canonical fixed base URL (never derived from request.host)
SITE_BASE_URL = "https://planteonline.ro"
REDIRECT_HOSTS_TO_APEX = {'www.planteonline.ro', 'vitaflora.ro', 'www.vitaflora.ro'}

# --- CSRF PROTECTION (Admin Forms & Admin AJAX Endpoints) ---
CSRF_PROTECTED_API_PATHS = {'/api/upload', '/api/plant/suggest-products', '/api/plant/autofill'}

def get_csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token

app.jinja_env.globals['csrf_token'] = get_csrf_token

@app.before_request
def verify_csrf_on_admin_post():
    if request.method != 'POST':
        return None
    path = request.path or ''
    if path.startswith('/admin/') or path in CSRF_PROTECTED_API_PATHS:
        expected = session.get('_csrf_token')
        provided = (
            request.form.get('csrf_token')
            or request.headers.get('X-CSRFToken')
            or request.headers.get('X-CSRF-Token')
            or ''
        )
        if not expected or not provided or not hmac.compare_digest(str(expected), str(provided)):
            if path.startswith('/api/'):
                return jsonify({'success': False, 'error': 'Token CSRF invalid sau expirat. Reîncărcați pagina.'}), 400
            flash('Sesiunea formularului a expirat (CSRF). Vă rugăm să reîncărcați pagina și să încercați din nou.', 'danger')
            safe_ref = request.referrer if is_safe_redirect_url(request.referrer) else url_for('admin_login')
            return redirect(safe_ref), 400
    return None

# Production vs local development mode (defaults strictly to production)
IS_PRODUCTION = (
    os.environ.get('FLASK_ENV', 'production').lower() != 'development'
    and os.environ.get('PLANTEONLINE_DEV', '0') != '1'
)

# Hardened Session Cookie & Production Configuration
app.config.update(
    DEBUG=False,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=True if IS_PRODUCTION else (os.environ.get('HTTPS_ENABLED', '0') == '1'),
    PERMANENT_SESSION_LIFETIME=datetime.timedelta(hours=8),
    TEMPLATES_AUTO_RELOAD=not IS_PRODUCTION,
)
app.jinja_env.auto_reload = not IS_PRODUCTION

DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')
LOG_DIR = os.environ.get('PLANTEONLINE_LOG_DIR', os.path.join(os.path.dirname(__file__), 'logs'))
UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), 'static', 'uploads')
IMPORT_DIR = os.path.join(os.path.dirname(__file__), 'import_produse')
PRODUSE_DIR = os.path.join(IMPORT_DIR, 'produse_recomandate')
SHOWCASE_DIR = os.path.join(IMPORT_DIR, 'termek_bemutato')
PDF_DIR = os.path.join(IMPORT_DIR, 'documente_pdf')

# Strictly raster image extensions only (removed 'svg' to prevent Stored SVG/XML XSS; blocked .php/.phtml/.phar)
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
FORBIDDEN_DOUBLE_EXT_PATTERN = re.compile(
    r'\.(php[0-9]?|phtml|phar|inc|pl|py|rb|sh|cgi|fcgi|asp|aspx|jsp|jspx|exe|dll|bat|cmd|ps1|vbs|js|mjs|html|htm|svg|htaccess|htpasswd)(\.|$)',
    re.IGNORECASE
)

for d in [DATA_DIR, LOG_DIR, UPLOAD_FOLDER, IMPORT_DIR, PRODUSE_DIR, SHOWCASE_DIR, PDF_DIR]:
    os.makedirs(d, exist_ok=True)

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16 MB max upload size (DoS protection)

def slugify_upload_filename(raw_filename):
    """Sanitize and slugify uploaded filenames to lowercase ASCII hyphens without spaces."""
    safe = secure_filename(raw_filename or '')
    if not safe:
        return ''
    base, ext = os.path.splitext(safe)
    base = unicodedata.normalize('NFKD', base).encode('ascii', 'ignore').decode('ascii').lower()
    base = re.sub(r'[^a-z0-9]+', '-', base).strip('-') or 'upload'
    return f"{base}{ext.lower()}"

LEGACY_UPLOAD_IMAGE_REDIRECTS = {
    "prod_2026_Florasol Amestec turba Universal.webp": "florasol-amestec-turba-universal.webp",
    "prod_2026_Humiflor Amestec turba Universal 20L.webp": "humiflor-amestec-turba-universal-20l.webp",
    "prod_2026_Plantasol Amestec turba  Universal.webp": "plantasol-amestec-turba-universal.webp",
    "prod_2026_Humiflor Substrat Orhidee.webp": "humiflor-substrat-orhidee.webp",
    "prod_2026_Nutrisol plante de camera.webp": "nutrisol-plante-de-camera.webp",
    "prod_2026_Nutrisol straturi inaltate.webp": "nutrisol-straturi-inaltate.webp",
    "prod_2026_Nutrislo Substrat Muscate.webp": "nutrislo-substrat-muscate.webp",
    "prod_2026_Florasol Solutie Nutritiva Universal.webp": "florasol-solutie-nutritiva-universal.webp",
    "prod_2026_Vitaflora Solutie Nutritiva Universal 1l.webp": "vitaflora-solutie-nutritiva-universal-1l.webp",
    "prod_2026_Florasol Solutie Nutritiva Muscate si plante de balcon.webp": "florasol-solutie-nutritiva-muscate-si-plante-de-balcon.webp",
    "prod_2026_Nutrisol Solutie Nutritiva pt Muscate si plante de balcon.webp": "nutrisol-solutie-nutritiva-pt-muscate-si-plante-de-balcon.webp",
    "prod_2026_Humiflor Solutie Nutritiva Plante de balcon.webp": "humiflor-solutie-nutritiva-plante-de-balcon.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Muscate 1l.webp": "vitaflora-solutie-nutritiva-pt-muscate-1l.webp",
    "prod_2026_Humiflor Solutie Nutritiva Plante de camera.webp": "humiflor-solutie-nutritiva-plante-de-camera.webp",
    "prod_2026_Nutrisol Solutie Nutritiva Plante Camera.webp": "nutrisol-solutie-nutritiva-plante-camera.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Plante decorative cu frunze 1l.webp": "vitaflora-solutie-nutritiva-pt-plante-decorative-cu-frunze-1l.webp",
    "prod_2026_Humiflor Solutie Nutritiva Plante de gradina.webp": "humiflor-solutie-nutritiva-plante-de-gradina.webp",
    "prod_2026_Nutrisol Solutie Nutritiva Plante de Gradina.webp": "nutrisol-solutie-nutritiva-plante-de-gradina.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Plante decorative cu Flori  1l.webp": "vitaflora-solutie-nutritiva-pt-plante-decorative-cu-flori-1l.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Stimularea infloririi 1l.webp": "vitaflora-solutie-nutritiva-pt-stimularea-infloririi-1l.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Gazon 1l.webp": "vitaflora-solutie-nutritiva-pt-gazon-1l.webp",
    "prod_2026_Vitaflora Solutie Nutritiva Plante Curgatoare 1L.webp": "vitaflora-solutie-nutritiva-plante-curgatoare-1l.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Orhidee 500ml.webp": "vitaflora-solutie-nutritiva-pt-orhidee-500ml.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Cactus 500ml.webp": "vitaflora-solutie-nutritiva-pt-cactus-500ml.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Conifere 1l.webp": "vitaflora-solutie-nutritiva-pt-conifere-1l.webp",
    "prod_2026_Vitaflora Solutie Nutritiva pt Capsuni si Legume 1l.webp": "vitaflora-solutie-nutritiva-pt-capsuni-si-legume-1l.webp",
    "prod_2026_Nutrisol Solutie de ingrijire ecologica a plantelor.webp": "nutrisol-solutie-de-ingrijire-ecologica-a-plantelor.webp",
    "prod_2026_Nutrisol Solutie de ingrijire organica a plantelor.webp": "nutrisol-solutie-de-ingrijire-organica-a-plantelor.webp",
    "prod_2026_Baton fertilizant plante cu flori.webp": "baton-fertilizant-plante-cu-flori.webp",
    "prod_2026_Baton fertilizant plante cu frunze.webp": "baton-fertilizant-plante-cu-frunze.webp",
    "prod_2026_Baton fertilizant orhidee.webp": "baton-fertilizant-orhidee.webp",
}

def allowed_file(filename, file_obj=None):
    """
    Validates filename extension, blocks dangerous double extensions (e.g. shell.php.jpg),
    and optionally inspects file header magic bytes to reject disguised PHP/HTML/script payloads
    or non-image files.
    """
    if not filename or '.' not in filename or '\x00' in filename:
        return False
    if FORBIDDEN_DOUBLE_EXT_PATTERN.search(filename):
        return False
    ext = filename.rsplit('.', 1)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return False
    if file_obj is not None and hasattr(file_obj, 'stream'):
        try:
            pos = file_obj.stream.tell()
            head = file_obj.stream.read(512)
            file_obj.stream.seek(pos)
            if not head:
                return False
            head_lower = head.lower()
            if b'<?php' in head_lower or b'<script' in head_lower or b'#!/usr' in head_lower or b'#!/bin' in head_lower:
                return False
            # Verify genuine raster image magic-byte signatures (PNG, JPEG, GIF, WEBP)
            is_png = head.startswith(b'\x89PNG\r\n\x1a\n')
            is_jpg = head.startswith(b'\xff\xd8\xff')
            is_gif = head.startswith((b'GIF87a', b'GIF89a'))
            is_webp = len(head) >= 12 and head[:4] == b'RIFF' and head[8:12] == b'WEBP'
            if not (is_png or is_jpg or is_gif or is_webp):
                return False
        except Exception:
            return False
    return True

def sanitize_external_url(raw_url):
    """Allows only safe http://, https://, or relative / paths; blocks javascript:, data:, php:, file: schemes."""
    if not raw_url:
        return ''
    u = raw_url.strip()
    if not u:
        return ''
    parsed = urllib.parse.urlsplit(u)
    if parsed.scheme and parsed.scheme.lower() not in ('http', 'https'):
        return ''
    if u.lower().startswith(('javascript:', 'data:', 'vbscript:', 'php:', 'file:', 'expect:')):
        return ''
    return u

def is_safe_redirect_url(target):
    """Prevents Open Redirect attacks on login `next` parameter."""
    if not target:
        return False
    target = target.strip().replace('\\', '/')
    if target.startswith('//'):
        return False
    ref_url = urllib.parse.urlparse(request.host_url)
    test_url = urllib.parse.urlparse(urllib.parse.urljoin(request.host_url, target))
    return test_url.scheme in ('http', 'https') and ref_url.netloc == test_url.netloc

# Helpers to load and save data
def load_json(filename):
    filepath = os.path.join(DATA_DIR, filename)
    if not os.path.exists(filepath):
        return [] if 's.json' in filename else {}
    with open(filepath, 'r', encoding='utf-8') as f:
        return json.load(f)

def save_json(filename, data):
    filepath = os.path.join(DATA_DIR, filename)
    tmp_path = f"{filepath}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, filepath)

# --- ANALYTICS & STATS HELPERS ---
def get_analytics():
    try:
        data = load_json('analytics.json')
    except (json.JSONDecodeError, OSError) as e:
        app.logger.error(f"Corrupted analytics.json recovered safely: {e}")
        data = {}
    if not data or not isinstance(data, dict) or 'traffic' not in data:
        data = {
            'traffic': {
                'total_visits': 0,
                'sources': {'google': 0, 'facebook': 0, 'instagram': 0, 'tiktok': 0, 'pinterest': 0, 'direct': 0},
                'recent_visits': []
            },
            'searches': {
                'total_searches': 0,
                'queries': {},
                'recent': []
            },
            'products': {
                'total_views': 0,
                'total_clicks': 0,
                'items': {}
            }
        }
    return data

def save_analytics(data):
    save_json('analytics.json', data)

def classify_referrer(referrer, utm_source):
    ref_lower = (referrer or '').lower()
    utm_lower = (utm_source or '').lower()

    if 'google' in ref_lower or 'google' in utm_lower:
        return 'google'
    elif 'facebook' in ref_lower or 'fb.me' in ref_lower or 'facebook' in utm_lower or utm_lower == 'fb':
        return 'facebook'
    elif 'instagram' in ref_lower or 'instagram' in utm_lower or utm_lower == 'ig':
        return 'instagram'
    elif 'tiktok' in ref_lower or 'tiktok' in utm_lower:
        return 'tiktok'
    elif 'pinterest' in ref_lower or 'pin.it' in ref_lower or 'pinterest' in utm_lower:
        return 'pinterest'
    else:
        return 'direct'

def record_visit(source, path, referrer):
    try:
        data = get_analytics()
        traffic = data.setdefault('traffic', {})
        traffic['total_visits'] = traffic.get('total_visits', 0) + 1
        sources = traffic.setdefault('sources', {'google': 0, 'facebook': 0, 'instagram': 0, 'tiktok': 0, 'pinterest': 0, 'direct': 0})
        sources[source] = sources.get(source, 0) + 1

        recent = traffic.setdefault('recent_visits', [])
        now_str = datetime.datetime.now().strftime('%d.%m.%Y %H:%M')
        clean_ref = referrer.replace('https://', '').replace('http://', '').strip('/') if referrer else 'Direct / Marcaj'
        recent.insert(0, {
            'timestamp': now_str,
            'source': source,
            'path': path,
            'referrer': clean_ref[:60]
        })
        traffic['recent_visits'] = recent[:35]
        save_analytics(data)
    except Exception as e:
        app.logger.error(f"Error in record_visit: {e}")

def record_search(query, target='plante', results_count=0):
    if not query or len(query.strip()) < 2:
        return
    q = query.strip().lower()
    try:
        data = get_analytics()
        searches = data.setdefault('searches', {})
        searches['total_searches'] = searches.get('total_searches', 0) + 1
        queries = searches.setdefault('queries', {})
        now_str = datetime.datetime.now().strftime('%d.%m.%Y %H:%M')

        if q in queries:
            queries[q]['count'] = queries[q].get('count', 0) + 1
            queries[q]['last_searched'] = now_str
            queries[q]['results_found'] = results_count
            queries[q]['target'] = target
        else:
            queries[q] = {
                'count': 1,
                'last_searched': now_str,
                'results_found': results_count,
                'target': target
            }

        recent = searches.setdefault('recent', [])
        recent.insert(0, {
            'query': q,
            'target': target,
            'timestamp': now_str,
            'results': results_count
        })
        searches['recent'] = recent[:35]
        save_analytics(data)
    except Exception as e:
        app.logger.error(f"Error in record_search: {e}")

def record_product_interaction(prod_id, interaction_type='view'):
    try:
        data = get_analytics()
        prods = data.setdefault('products', {})
        if interaction_type == 'click':
            prods['total_clicks'] = prods.get('total_clicks', 0) + 1
        else:
            prods['total_views'] = prods.get('total_views', 0) + 1

        items = prods.setdefault('items', {})
        pid_str = str(prod_id)
        now_str = datetime.datetime.now().strftime('%d.%m.%Y %H:%M')

        catalog_prods = load_json('products.json')
        p_info = next((p for p in catalog_prods if p['id'] == prod_id), None)
        p_name = p_info['name'] if p_info else f"Produs #{prod_id}"
        p_brand = p_info.get('brand', 'Florasol') if p_info else 'Florasol'
        p_img = p_info.get('image_url', '') if p_info else ''

        if pid_str in items:
            if interaction_type == 'click':
                items[pid_str]['clicks'] = items[pid_str].get('clicks', 0) + 1
            else:
                items[pid_str]['views'] = items[pid_str].get('views', 0) + 1
            items[pid_str]['last_interacted'] = now_str
            if p_img and not items[pid_str].get('image_url'):
                items[pid_str]['image_url'] = p_img
        else:
            items[pid_str] = {
                'name': p_name,
                'brand': p_brand,
                'views': 1 if interaction_type == 'view' else 0,
                'clicks': 1 if interaction_type == 'click' else 0,
                'last_interacted': now_str,
                'image_url': p_img
            }
        save_analytics(data)
    except Exception as e:
        app.logger.error(f"Error in record_product_interaction: {e}")

# --- WAF & PHP VULNERABILITY / PROBE SHIELD (CVE-2024-4577, PHP-CGI, PHP-FPM, PHPUnit, Path Traversal) ---
PHP_EXPLOIT_QUERY_PATTERNS = re.compile(
    r'(%ad|\xad|allow_url_include|auto_prepend_file|auto_append_file|php://|data://|expect://|phar://|zip://|'
    r'eval-stdin\.php|invokefunction|call_user_func_array|think\\app|\.\./|%2e%2e|%00)',
    re.IGNORECASE
)
FORBIDDEN_PROBE_PATHS = (
    '/wp-admin', '/wp-login', '/wp-content', '/wp-includes', '/xmlrpc.php',
    '/vendor/phpunit', '/phpunit', '/.env', '/.git', '/.htaccess', '/.htpasswd',
    '/phpinfo', '/phpmyadmin', '/pma', '/adminer', '/cgi-bin'
)
LEGACY_PHP_REDIRECTS = {
    '/index.php': '/',
    '/calendar.php': '/calendar',
    '/articole.php': '/articole',
    '/plante.php': '/plante-az',
    '/despre_noi.php': '/despre-noi',
    '/despre.php': '/despre-noi',
}

# --- BOT ACCESS CONTROL & UNKNOWN BOT THROTTLING (10s) ---
ALLOWED_BOT_UAS = (
    'googlebot', 'bingbot', 'duckduckbot', 'applebot', 'yandex', 'baiduspider',
    'oai-searchbot', 'chatgpt-user', 'perplexitybot', 'perplexity-user',
    'claude-searchbot', 'claude-user'
)
BLOCKED_TRAINING_BOT_UAS = (
    'gptbot', 'google-extended', 'claudebot', 'anthropic-ai', 'applebot-extended',
    'ccbot', 'bytespider', 'meta-externalagent', 'facebookbot', 'amazonbot'
)
UNKNOWN_BOT_INDICATORS = (
    'bot', 'crawler', 'spider', 'scraper', 'python-requests', 'python-urllib',
    'curl/', 'wget/', 'httpx', 'aiohttp', 'scrapy', 'go-http-client', 'java/'
)
_UNKNOWN_BOT_LAST_SEEN = {}
UNKNOWN_BOT_THROTTLE_SECONDS = 10

@app.before_request
def security_waf_and_php_shield():
    path = request.path or ''
    path_lower = path.lower()
    raw_qs = request.query_string.decode('latin-1', errors='ignore')

    # 1. Block PHP-CGI Argument Injection (CVE-2024-4577 soft-hyphen %ADd), stream wrappers, and RCE payloads
    if PHP_EXPLOIT_QUERY_PATTERNS.search(raw_qs) or PHP_EXPLOIT_QUERY_PATTERNS.search(path_lower):
        abort(403)

    # 2. Block common vulnerability scanner & botnet probe paths
    if any(path_lower.startswith(p) for p in FORBIDDEN_PROBE_PATHS):
        abort(403)

    # 3. Handle .php/.phtml/.phar requests safely:
    #    - 301-redirect known legacy PlanteOnline.ro pages (calendar.php, articole.php, etc.)
    #    - Block all unknown/malicious .php/.phtml/.phar probes with 403 Forbidden
    if path_lower.endswith(('.php', '.phtml', '.phar', '.php5', '.php7', '.php8', '.inc', '.cgi')):
        if path_lower in LEGACY_PHP_REDIRECTS and request.method in ('GET', 'HEAD'):
            return redirect(LEGACY_PHP_REDIRECTS[path_lower], code=301)
        abort(403)

    # 4. CSRF Same-Origin Verification for Admin & Upload POST requests
    if request.method == 'POST' and (path_lower.startswith('/admin') or path_lower.startswith('/api/upload')):
        origin = request.headers.get('Origin') or request.headers.get('Referer')
        if origin:
            parsed_origin = urllib.parse.urlparse(origin)
            parsed_host = urllib.parse.urlparse(request.host_url)
            if parsed_origin.netloc and parsed_origin.netloc != parsed_host.netloc:
                abort(403)

    # 5. Server-side AI Training Bot enforcement & Unknown Bot 10s throttling
    if path_lower != '/robots.txt' and not path_lower.startswith('/static/'):
        ua = (request.headers.get('User-Agent') or '').lower()
        # Note: check 'applebot-extended' before 'applebot' and 'claudebot' before 'claude-'
        if any(b in ua for b in BLOCKED_TRAINING_BOT_UAS):
            abort(403)
        is_allowed_bot = any(b in ua for b in ALLOWED_BOT_UAS)
        if not is_allowed_bot and (not ua or any(ind in ua for ind in UNKNOWN_BOT_INDICATORS)):
            client_ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or 'unknown').split(',')[0].strip()
            now_ts = time.time()
            last_ts = _UNKNOWN_BOT_LAST_SEEN.get(client_ip, 0)
            if now_ts - last_ts < UNKNOWN_BOT_THROTTLE_SECONDS:
                resp = jsonify({'error': 'Rate limit exceeded for automated clients. Retry after 10 seconds.'})
                resp.status_code = 429
                resp.headers['Retry-After'] = str(UNKNOWN_BOT_THROTTLE_SECONDS)
                return resp
            _UNKNOWN_BOT_LAST_SEEN[client_ip] = now_ts
            if len(_UNKNOWN_BOT_LAST_SEEN) > 5000:
                _UNKNOWN_BOT_LAST_SEEN.clear()

@app.errorhandler(404)
def page_not_found_handler(error):
    if request.path.startswith('/api/'):
        return jsonify({'error': 'Resursa solicitată nu a fost găsită (404).'}), 404
    return (
        '<!DOCTYPE html><html lang="ro"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1.0">'
        '<title>404 - Pagina nu a fost găsită | PlanteOnline.ro</title></head>'
        '<body style="background:#F4F7F4;font-family:Inter,system-ui,sans-serif;color:#1c1917;display:flex;align-items:center;justify-content:center;min-height:90vh;margin:0;padding:1rem;">'
        '<div style="background:#fff;border:1px solid #e7e5e4;border-radius:1.5rem;padding:2.5rem;max-width:440px;text-align:center;box-shadow:0 4px 20px rgba(0,0,0,0.05);">'
        '<div style="font-size:2.5rem;font-weight:800;color:#15803d;margin-bottom:0.5rem;">404</div>'
        '<h1 style="font-size:1.25rem;margin:0 0 0.75rem;">Pagina solicitată nu a fost găsită</h1>'
        '<p style="font-size:0.85rem;color:#57534e;line-height:1.6;margin-bottom:1.5rem;">Adresa pe care încercați să o accesați nu există sau a fost mutată în noul catalog PlanteOnline.ro.</p>'
        '<a href="/" style="display:inline-block;background:#15803d;color:#fff;text-decoration:none;padding:0.65rem 1.4rem;border-radius:0.75rem;font-size:0.8rem;font-weight:600;">Înapoi la Pagina Principală</a>'
        '</div></body></html>'
    ), 404

@app.errorhandler(413)
def request_entity_too_large(error):
    if request.path.startswith('/api/'):
        return jsonify({'error': 'Fișierul încărcat depășește limita maximă admisă (16 MB).'}), 413
    flash('Fișierul încărcat este prea mare! Limita maximă admisă este de 16 MB.', 'danger')
    safe_ref = request.referrer if is_safe_redirect_url(request.referrer) else url_for('home')
    return redirect(safe_ref)

@app.after_request
def add_security_headers(response):
    # Prevent MIME-sniffing (stops disguised image uploads from executing as HTML/JS/PHP)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    # Prevent Clickjacking
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    # Strict Referrer Policy
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    # Cross-domain policy & permissions hardening
    response.headers['X-Permitted-Cross-Domain-Policies'] = 'none'
    response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=()'
    response.headers['Strict-Transport-Security'] = 'max-age=31536000'
    response.headers['Content-Security-Policy'] = "frame-ancestors 'self'; object-src 'none'; base-uri 'self';"
    response.headers['Content-Security-Policy-Report-Only'] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://www.googletagmanager.com https://www.google-analytics.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: https:; "
        "connect-src 'self' https://www.googletagmanager.com https://www.google-analytics.com https://region1.google-analytics.com; "
        "frame-ancestors 'self'; object-src 'none'; base-uri 'self';"
    )
    # Hide underlying server details
    response.headers.pop('Server', None)
    response.headers.pop('X-Powered-By', None)
    return response

@app.before_request
def redirect_www_to_apex():
    host = (request.host or '').lower().split(':')[0]
    if host in REDIRECT_HOSTS_TO_APEX:
        path = request.full_path or '/'
        if path.endswith('?'):
            path = path[:-1]
        if not path.startswith('/'):
            path = '/' + path
        return redirect(f"{SITE_BASE_URL}{path}", code=301)
    # 301-redirect legacy space-containing product image URLs to clean slugified URLs
    req_path = request.path or ''
    if req_path.startswith('/static/uploads/'):
        old_name = req_path[len('/static/uploads/'):]
        new_name = LEGACY_UPLOAD_IMAGE_REDIRECTS.get(old_name)
        if new_name:
            return redirect(f"{SITE_BASE_URL}/static/uploads/{new_name}", code=301)
    return None

@app.before_request
def auto_track_visitor():
    path = request.path
    if (path.startswith('/static') or 
        path.startswith('/api') or 
        path.startswith('/admin') or 
        path.startswith('/showcase_img') or 
        path == '/favicon.ico' or
        path.lower().endswith(('.php', '.phtml', '.phar', '.env'))):
        return

    # Do NOT create a session cookie for anonymous public visitors (GDPR / privacy).
    # Only record visit on external referrer or explicit UTM campaign, ignoring bots.
    ua = (request.headers.get('User-Agent') or '').lower()
    if any(b in ua for b in ('bot', 'crawler', 'spider', 'slurp', 'curl', 'wget', 'python', 'headless')):
        return

    referrer = request.referrer or ''
    utm = request.args.get('utm_source') or request.args.get('ref') or ''
    is_internal_ref = bool(referrer and ('planteonline.ro' in referrer.lower() or '127.0.0.1' in referrer.lower()))
    if utm or (referrer and not is_internal_ref):
        source = classify_referrer(referrer, utm)
        record_visit(source, path[:120], referrer)

@app.template_filter('plant_seo_title')
def plant_seo_title_filter(plant):
    name = (plant.get('name') or '').strip()
    latin = (plant.get('latin_name') or '').strip()
    if latin and latin.lower() not in name.lower():
        core = f"{name} ({latin})"
    else:
        core = name or latin or 'Plantă'
    full = f"{core} – îngrijire | PlanteOnline"
    if len(full) <= 65:
        return full
    short = f"{core} – îngrijire"
    if len(short) <= 65:
        return short
    return f"{name} – îngrijire | PlanteOnline" if len(f"{name} – îngrijire | PlanteOnline") <= 65 else name

@app.template_filter('tel_href')
def tel_href_filter(phone):
    digits = re.sub(r'[^0-9+]', '', str(phone or ''))
    if digits.startswith('0') and len(digits) == 10:
        return '+4' + digits
    return digits

# Template filter to render articles in clean, readable typography matching product descriptions
@app.template_filter('format_article')
def format_article_filter(content):
    if not content:
        return ""
    
    lines = content.strip().split('\n')
    html_parts = []
    in_list = False
    
    for raw_line in lines:
        # Escape raw HTML characters first to prevent Stored XSS when combined with |safe
        line = str(escape(raw_line.strip()))
        if not line:
            if in_list:
                html_parts.append('</div>')
                in_list = False
            continue
            
        # Check for H3 heading (### Title)
        if line.startswith('### '):
            if in_list:
                html_parts.append('</div>')
                in_list = False
            title = line[4:].strip()
            html_parts.append(
                f'<div class="mt-8 mb-3 pt-4 border-t border-stone-100">'
                f'<h3 class="text-base sm:text-lg font-serif font-bold text-stone-900 flex items-center">'
                f'<span class="w-2.5 h-2.5 rounded-full bg-botanic-600 mr-2.5 shrink-0"></span>'
                f'<span>{title}</span>'
                f'</h3>'
                f'</div>'
            )
        # Check for bold subheading (**Title**)
        elif (line.startswith('**') and line.endswith('**')) or (line.startswith('**') and ':' in line and line.count('**') >= 2):
            if in_list:
                html_parts.append('</div>')
                in_list = False
            sub_text = line
            if sub_text.startswith('**') and sub_text.endswith('**') and sub_text.count('**') == 2:
                sub_text = sub_text[2:-2].strip()
            else:
                sub_text = re.sub(r'\*\*(.*?)\*\*', r'<span class="font-bold text-stone-900">\1</span>', sub_text)
            html_parts.append(
                f'<h4 class="text-xs sm:text-sm font-bold text-stone-900 mt-5 mb-2 text-botanic-950 flex items-center">'
                f'<span class="w-1.5 h-1.5 rounded-full bg-amber-500 mr-2 shrink-0"></span>'
                f'<span>{sub_text}</span>'
                f'</h4>'
            )
        # Check for bullet point (• or -)
        elif line.startswith('• ') or line.startswith('- '):
            if not in_list:
                html_parts.append('<div class="space-y-2.5 my-3 pl-1 sm:pl-2">')
                in_list = True
            item_text = line[2:].strip()
            bold_match = re.match(r'^\*\*(.*?)\*\*(.*)', item_text)
            if bold_match:
                item_content = f'<strong class="text-stone-900 font-semibold">{bold_match.group(1)}</strong>{bold_match.group(2)}'
            else:
                item_content = re.sub(r'\*\*(.*?)\*\*', r'<strong class="text-stone-900 font-semibold">\1</strong>', item_text)
            html_parts.append(
                f'<div class="flex items-start space-x-2.5">'
                f'<span class="w-1.5 h-1.5 rounded-full bg-botanic-500 mt-2 shrink-0"></span>'
                f'<p class="text-stone-600 text-xs sm:text-sm leading-relaxed text-justify flex-1 m-0">{item_content}</p>'
                f'</div>'
            )
        else:
            if in_list:
                html_parts.append('</div>')
                in_list = False
            formatted_line = re.sub(r'\*\*(.*?)\*\*', r'<strong class="text-stone-900 font-semibold">\1</strong>', line)
            html_parts.append(
                f'<p class="text-stone-600 text-xs sm:text-sm leading-relaxed text-justify mb-4">{formatted_line}</p>'
            )
            
    if in_list:
        html_parts.append('</div>')
        
    return '\n'.join(html_parts)


@app.template_filter('format_product_desc')
def format_product_desc_filter(content):
    if not content:
        return ""

    SECTION_HEADINGS = (
        'avantaje principale', 'beneficii principale',
        'compoziție și caracteristici tehnice', 'compozitie si caracteristici tehnice',
        'compoziție(npk)', 'compozitie(npk)',
        'mod de aplicare și instrucțiuni pas cu pas',
        'mod de aplicare și sfaturi de utilizare',
        'mod de aplicare', 'mod de utilizare și dozare',
        'sfaturi de utilizare', 'recomandări de utilizare',
    )
    INLINE_LABELS = (
        'Utilizare:', 'Dozare:', 'Mod de administrare:',
        'Compoziţie:', 'Compoziție:', 'Substanță activă:',
        'Efect nutritiv:', 'Ambalare disponibilă:'
    )

    lines = str(content).strip().split('\n')
    html_parts = []
    in_list = False

    def close_list():
        nonlocal in_list
        if in_list:
            html_parts.append('</ul>')
            in_list = False

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            close_list()
            continue

        safe_line = str(escape(stripped))
        lower_no_colon = stripped.rstrip(':').strip().lower()

        # 1. Standalone section headings (e.g., "Avantaje principale:", "Compoziție și caracteristici tehnice:")
        if lower_no_colon in SECTION_HEADINGS or (stripped.endswith(':') and len(stripped) <= 52 and not stripped.startswith(('•', '-', 'Pasul'))):
            close_list()
            heading_text = safe_line.rstrip(':')
            html_parts.append(
                f'<h4 class="text-xs sm:text-sm font-bold text-botanic-950 mt-4 mb-2 pt-2.5 border-t border-stone-200/70 flex items-center">'
                f'<span class="w-2 h-2 rounded-full bg-botanic-600 mr-2 shrink-0"></span>'
                f'<span>{heading_text}</span>'
                f'</h4>'
            )
            continue

        # 2. Inline labeled section (e.g., "Utilizare: ...", "Dozare: ...", "Compoziţie: ...")
        matched_inline = False
        for lbl in INLINE_LABELS:
            if stripped.startswith(lbl):
                close_list()
                rest = str(escape(stripped[len(lbl):].strip()))
                safe_lbl = str(escape(lbl))
                if lbl == 'Ambalare disponibilă:':
                    html_parts.append(
                        f'<div class="mt-3 pt-2.5 border-t border-stone-200/70 text-xs sm:text-sm text-stone-800">'
                        f'<strong class="font-bold text-botanic-900">{safe_lbl}</strong> <span class="font-semibold">{rest}</span>'
                        f'</div>'
                    )
                else:
                    html_parts.append(
                        f'<div class="my-2.5 p-3 rounded-xl bg-white border border-stone-200/80 text-xs sm:text-sm text-stone-700 leading-relaxed text-justify">'
                        f'<strong class="font-bold text-botanic-900">{safe_lbl}</strong> {rest}'
                        f'</div>'
                    )
                matched_inline = True
                break
        if matched_inline:
            continue

        # 3. Bullet points or step-by-step instructions
        if stripped.startswith(('•', '- ', 'Pasul ')):
            if not in_list:
                html_parts.append('<ul class="space-y-2 my-2.5 pl-1 list-none">')
                in_list = True
            item_raw = stripped.lstrip('•-\t ').strip()
            step_match = re.match(r'^(Pasul\s+\d+)\s*:\s*(.*)', item_raw, flags=re.IGNORECASE)
            if step_match:
                step_badge = str(escape(step_match.group(1)))
                step_body = str(escape(step_match.group(2)))
                html_parts.append(
                    f'<li class="flex items-start space-x-2 text-xs sm:text-sm text-stone-700 leading-relaxed text-justify">'
                    f'<span class="inline-flex items-center px-2 py-0.5 rounded-md bg-botanic-100 text-botanic-800 text-[11px] font-bold shrink-0 mt-0.5">{step_badge}</span>'
                    f'<span class="flex-1">{step_body}</span>'
                    f'</li>'
                )
            else:
                colon_idx = item_raw.find(':')
                if 0 < colon_idx <= 38:
                    prefix = str(escape(item_raw[:colon_idx + 1]))
                    body = str(escape(item_raw[colon_idx + 1:].strip()))
                    item_html = f'<strong class="font-semibold text-stone-900">{prefix}</strong> {body}'
                else:
                    item_html = str(escape(item_raw))
                html_parts.append(
                    f'<li class="flex items-start space-x-2 text-xs sm:text-sm text-stone-700 leading-relaxed text-justify">'
                    f'<span class="w-1.5 h-1.5 rounded-full bg-botanic-600 mt-2 shrink-0"></span>'
                    f'<span class="flex-1">{item_html}</span>'
                    f'</li>'
                )
            continue

        # 4. Standard paragraph
        close_list()
        html_parts.append(
            f'<p class="text-stone-700 text-xs sm:text-sm leading-relaxed text-justify mb-2.5">{safe_line}</p>'
        )

    close_list()
    return '\n'.join(html_parts)


@app.template_filter('format_advice')
def format_advice_filter(text):
    if not text:
        return []
    lines = [line.strip() for line in str(text).split('\n') if line.strip()]
    items = []
    for line in lines:
        cleaned = line.lstrip('•-* ').strip()
        if not cleaned:
            continue
        colon_pos = cleaned.find(':')
        if 0 < colon_pos <= 55:
            prefix = cleaned[:colon_pos+1]
            content = cleaned[colon_pos+1:].strip()
            items.append({'prefix': prefix, 'content': content})
        else:
            items.append({'prefix': '', 'content': cleaned})
    return items

def is_vitaflora_solutie_nutritiva(name):
    if not name:
        return False
    clean = name.lower()
    for src, dst in [('ț', 't'), ('ș', 's'), ('ă', 'a'), ('â', 'a'), ('î', 'i')]:
        clean = clean.replace(src, dst)
    return 'vitaflora solutie nutritiva' in clean

def shuffle_products_with_constraints(products, prev_was_v=False):
    """
    Randomizes products obeying two strict user rules:
    Rule 1: All products appear once before any product repeats (complete cycle).
    Rule 2: 'Vitaflora Solutie Nutritiva' products cannot appear consecutively,
            unless no other non-Vitaflora products remain in the cycle.
    """
    if not products:
        return []
    
    tagged = []
    for p in products:
        p_copy = dict(p)
        p_copy['is_vitaflora_solutie'] = is_vitaflora_solutie_nutritiva(p_copy.get('name', ''))
        tagged.append(p_copy)
        
    v_items = [p for p in tagged if p['is_vitaflora_solutie']]
    other_items = [p for p in tagged if not p['is_vitaflora_solutie']]
    
    v_shuffled = list(v_items)
    other_shuffled = list(other_items)
    random.shuffle(v_shuffled)
    random.shuffle(other_shuffled)
    
    total_slots = len(other_shuffled) + 1
    available_slots = list(range(total_slots))
    if prev_was_v and 0 in available_slots:
        available_slots.remove(0)
        
    num_v = len(v_shuffled)
    slot_counts = {s: 0 for s in range(total_slots)}
    
    if num_v <= len(available_slots):
        for s in random.sample(available_slots, num_v):
            slot_counts[s] = 1
    else:
        for s in available_slots:
            slot_counts[s] = 1
        rem = num_v - len(available_slots)
        pool = available_slots if available_slots else list(range(total_slots))
        for _ in range(rem):
            slot_counts[random.choice(pool)] += 1
            
    result = []
    v_idx = 0
    for slot in range(total_slots):
        for _ in range(slot_counts.get(slot, 0)):
            result.append(v_shuffled[v_idx])
            v_idx += 1
        if slot < len(other_shuffled):
            result.append(other_shuffled[slot])
            
    return result

# Product Menu Categories for "Produse Recomandate" Navigation & Catalog Page
PRODUCT_MENU_CATEGORIES = [
    {
        'slug': 'pamant-flori',
        'name': 'Amestec turbă / Pământ de flori',
        'short_name': 'Amestec turbă / Pământ de flori',
        'icon': 'layers',
        'description': 'Substraturi profesionale și pământ de flori universal sau specializat (Florasol, Humiflor, Plantasol, Nutrisol) cu pH controlat și structură optimă de aerisire.',
        'long_description_html': (
            '<p>Alegerea unui <strong>amestec de turbă și pământ de flori</strong> de calitate reprezintă baza dezvoltării sănătoase a oricărei plante cultivate în ghiveci, jardinieră sau grădină. Substraturile profesionale din gama <strong>Florasol, Humiflor, Plantasol și Nutrisol</strong> sunt formulate din turbă blondă (oligotrofă) și turbă neagră (eutrofă), îmbogățite cu humus activ și compost vegetal pentru a oferi rădăcinilor echilibrul ideal între reținerea apei și drenajul aerului.</p>'
            '<h3>Cum alegi pământul de flori potrivit și ce avantaje oferă?</h3>'
            '<p>Spre deosebire de pământul obișnuit de grădină — care se tasează rapid în ghiveci, blochează oxigenarea rădăcinilor și poate conține semințe de buruieni sau agenți patogeni — un substrat certificat are un <strong>pH calibrat (6,0 – 7,0)</strong> și o structură fibroasă afânată. Pământul universal (precum <em>Florasol Universal</em> în ambalaje de 5 L, 10 L, 20 L, 40 L sau <em>Humiflor</em> și <em>Plantasol</em> în saci de până la 50 L) este ideal pentru majoritatea florilor de interior și exterior, în timp ce substraturile dedicate (pentru orhidee epifite, mușcate de balcon sau straturi înălțate de grădină) răspund cerințelor specifice fiecărei culturi.</p>'
            '<h3>Recomandări la plantare și transplantare</h3>'
            '<p>Transplantarea plantelor de apartament se realizează primăvara, într-un vas cu orificii de scurgere, folosind întotdeauna substrat proaspăt. Rezerva nutritivă din amestecul de turbă hrănește planta în primele 3–4 săptămâni după plantare, urmând ca ulterior nutriția să fie completată regulat cu soluții nutritive lichide sau batoane fertilizante.</p>'
        )
    },
    {
        'slug': 'solutii-nutritive',
        'name': 'Soluții Nutritive / Îngrășăminte lichide',
        'short_name': 'Soluții Nutritive / Îngrășăminte lichide',
        'icon': 'droplets',
        'description': 'Îngrășăminte lichide concentrate cu macro- și microelemente esențiale (Florasol, Nutrisol, Humiflor, Vitaflora) pentru plante de apartament, balcon, mușcate și grădină.',
        'long_description_html': (
            '<p>Plantele cultivate în ghivece și jardiniere epuizează rapid rezervele minerale din sol din cauza volumului limitat de substrat și a udărilor repetate. <strong>Soluțiile nutritive și îngrășămintele lichide concentrate</strong> din gamele <strong>Florasol, Vitaflora, Humiflor și Nutrisol</strong> asigură aportul complet de macroelemente — Azot (N), Fosfor (P), Potasiu (K) — și microelemente chelatate (Fier, Magneziu, Bor, Cupru, Mangan, Zinc), dizolvându-se instantaneu în apa de udare pentru o absorbție radiculară rapidă și uniformă.</p>'
            '<h3>Formule specializate pentru fiecare grupă de plante</h3>'
            '<p>Fiecare specie are nevoi metabolice diferite: plantele decorative prin frunze (Ficus, Monstera, Palmieri, Ferigi) necesită un conținut mai ridicat de azot pentru un frunziș verde intens; mușcatele și plantele curgătoare de balcon (Petunii, Surfinii) au nevoie de fosfor, potasiu și fier suplimentar pentru înflorire continuă și prevenirea îngălbenirii frunzelor (cloroză ferică); iar orhideele, cactușii și coniferele necesită formule cu salinitate redusă și raport NPK dedicat.</p>'
            '<h3>Mod corect de dozare și aplicare</h3>'
            '<p>Îngrășămintele lichide se diluează în apa de udare conform instrucțiunilor de pe fiecare flacon (disponibile în variante de 0.1 L, 0.5 L și 1 L) și se aplică săptămânal în sezonul de creștere activă (martie – octombrie), respectiv la 2–4 săptămâni în perioada de repaus hibernal, întotdeauna pe substratul umezit în prealabil.</p>'
        )
    },
    {
        'slug': 'ingrijire-plante',
        'name': 'Soluții de îngrijire plante',
        'short_name': 'Soluții de îngrijire plante',
        'icon': 'shield-check',
        'description': 'Soluții ecologice și organice cu pulverizator (Florasol, Nutrisol) pentru curățarea frunzelor, fortificarea plantelor și protecție naturală.',
        'long_description_html': (
            '<p>Categoria <strong>Soluții de îngrijire plante</strong> reunește spray-uri ecologice și organice gata de utilizare, ambalate în flacoane ergonomice cu pulverizator (0.5 L), create pentru igienizarea foliară, revitalizarea și protecția naturală a plantelor ornamentale de interior și exterior, fără utilizarea pesticidelor chimice agresive.</p>'
            '<h3>Protecție ecologică cu săpun de potasiu și extract organic de urzică</h3>'
            '<p>Produsele pe bază de <strong>oleat de potasiu (săpun K)</strong> — precum <em>Florasol Soluție Ecologică</em> și <em>Nutrisol Soluție de Îngrijire Ecologică</em> — curăță eficient praful, depunerile calcaroase și secrețiile lipicioase („roua de miere”) de pe stomatele frunzelor, limitând totodată dezvoltarea insectelor fitofage cu corp moale (afide, musculiță albă, acarieni). În completare, <em>Nutrisol Soluție de Îngrijire Organică</em> pe bază de <strong>extract natural de urzică (Urtica)</strong> furnizează siliciu și fier organic care întăresc pereții celulari ai frunzelor și cresc imunitatea naturală a plantelor.</p>'
        )
    },
    {
        'slug': 'batoane-fertilizante',
        'name': 'Batoane fertilizante / Îngrășăminte solide',
        'short_name': 'Batoane fertilizante / Îngrășăminte solide',
        'icon': 'sparkles',
        'description': 'Batoane nutritive cu eliberare treptată timp de 3 luni (Vitaflora) pentru plante decorative cu flori, plante cu frunze și orhidee.',
        'long_description_html': (
            '<p><strong>Batoanele fertilizante cu eliberare treptată Vitaflora</strong> oferă cea mai practică și sigură metodă de hrănire pe termen lung a plantelor din ghivece și jardiniere. O singură aplicare în substrat asigură nutriția completă și echilibrată a plantei timp de <strong>3 luni (90 de zile)</strong>, eliberând progresiv substanțele active la fiecare udare.</p>'
            '<h3>Avantajele batoanelor nutritive pentru flori, plante verzi și orhidee</h3>'
            '<p>Eliminând riscul de supradozare și nevoia măsurării săptămânale a soluțiilor lichide, batoanele fertilizante sunt disponibile în trei variante specializate: pentru <strong>plante decorative cu flori</strong> (30 g / 30 bucăți, bogate în fosfor și potasiu pentru stimularea bobocilor), pentru <strong>plante decorative prin frunze</strong> (30 g / 30 bucăți, bogate în azot și magneziu pentru frunziș bogat) și pentru <strong>orhidee</strong> (15 g / 15 bucăți, cu formulă delicată adaptată scoarței de pin și rădăcinilor sensibile).</p>'
        )
    }
]

ALL_PRODUCTS_LONG_DESC_HTML = (
    '<p>Catalogul oficial de <strong>produse horticole PlanteOnline.ro</strong> reunește 32 de produse profesionale distribuite și fabricate de <strong>Societatea Mont Rose S.R.L.</strong> (fondată în anul 2001): producător al mărcii <strong>Florasol</strong> și distribuitor oficial al mărcilor <strong>Humiflor, Nutrisol, Plantasol, Vitaflora și Florimo</strong> în România.</p>'
    '<h3>Ghid complet de selecție: Substraturi, Fertilizanți Lichizi, Batoane și Îngrijire Ecologică</h3>'
    '<p>Pentru o dezvoltare viguroasă și o înflorire spectaculoasă, plantele de apartament, balcon și grădină au nevoie de trei elemente complementare: un <strong>pământ de flori / substrat de turbă</strong> cu pH și drenaj adaptate speciei, o <strong>nutriție regulată</strong> (sub formă de soluții nutritive lichide sau batoane fertilizante cu eliberare lentă pe 3 luni) și o <strong>îngrijire foliară ecologică</strong> care să mențină frunzele curate și rezistente. Selectează orice produs din lista de mai sus pentru a consulta fișa tehnică detaliată, compoziția NPK/pH, ambalajele disponibile și instrucțiunile de aplicare pas cu pas.</p>'
)

PLANT_CATEGORIES_META = [
    {
        'slug': 'plante-de-apartament',
        'name': 'Plante de apartament',
        'display_name': 'Plante de apartament',
        'title': 'Plante de Apartament și Interior',
        'short_desc': 'Specii decorative prin frunze și flori adaptate pentru cultivarea în ghivece, în locuințe, birouri și spații interioare.',
        'long_desc_html': (
            '<p>Categoria <strong>Plante de apartament</strong> cuprinde specii tropicale și subtropicale cultivate în ghivece pentru frunzișul lor spectaculos (<em>Ficus, Monstera, Dracaena, Dieffenbachia, Filodendron, Calathea, Schefflera, Zamioculcas, Sansevieria</em>) sau pentru înflorirea lor îndelungată în spații interioare (<em>Spatifilum, Anthurium, Afelandra, Violete africane, Orhidee Phalaenopsis, Kalanchoe, Guzmania</em>).</p>'
            '<h3>Lumină, udare și substrat recomandat pentru plantele de interior</h3>'
            '<p>Majoritatea plantelor de cameră preferă lumina naturală intensă, dar filtrată (fără soare arzător direct pe frunze în lunile de vară), temperaturi constante între 18–25 °C și o udare moderată, lăsând stratul superior al substratului să se zvânte între două udări. La transplantare se recomandă <a href="/produs/18" class="text-botanic-700 hover:underline font-semibold">Nutrisol Pământ de flori pentru Plante de Cameră</a> sau <a href="/produs/4" class="text-botanic-700 hover:underline font-semibold">Florasol</a> / <a href="/produs/7" class="text-botanic-700 hover:underline font-semibold">Humiflor</a> / <a href="/produs/20" class="text-botanic-700 hover:underline font-semibold">Plantasol Amestec turbă Universal</a>, iar pentru hrănirea regulată, <a href="/produs/13" class="text-botanic-700 hover:underline font-semibold">Nutrisol Soluție Nutritivă pentru Plante de Cameră</a>, <a href="/produs/31" class="text-botanic-700 hover:underline font-semibold">Vitaflora pentru Plante Decorative cu Frunze</a>, <a href="/produs/30" class="text-botanic-700 hover:underline font-semibold">Vitaflora pentru Plante cu Flori</a> ori <a href="/produs/3" class="text-botanic-700 hover:underline font-semibold">Batoanele Fertilizante Vitaflora</a> cu efect timp de 3 luni.</p>'
        )
    },
    {
        'slug': 'perene',
        'name': 'Perene',
        'display_name': 'Perene',
        'title': 'Plante Perene de Grădină',
        'short_desc': 'Plante erbacee și flori perene rezistente peste iarnă, care reînfloresc an de an în straturi, borduri și rocării.',
        'long_desc_html': (
            '<p><strong>Plantele perene</strong> reprezintă coloana vertebrală a oricărei grădini ornamentale durabile. După plantare, sistemul lor radicular supraviețuiește în sol peste iarnă, regenerând în fiecare primăvară tufe mai bogate și înfloriri tot mai spectaculoase (<em>Lavandă, Hosta, Hemerocallis, Bujori, Iris, Echinacea, Rudbeckia, Phlox, Sedum, Bergenia, Heuchera, Astilbe</em>).</p>'
            '<h3>Îngrijirea și fertilizarea florilor perene</h3>'
            '<p>La înființarea straturilor perene, îmbogățirea solului local cu <a href="/produs/19" class="text-botanic-700 hover:underline font-semibold">Nutrisol Pământ pentru Plante de Grădină și Straturi Înălțate</a> sau <a href="/produs/4" class="text-botanic-700 hover:underline font-semibold">Florasol</a> / <a href="/produs/7" class="text-botanic-700 hover:underline font-semibold">Humiflor Universal</a> asigură o înrădăcinare profundă și un drenaj optim. Din aprilie până în august, administrarea regulată a <a href="/produs/10" class="text-botanic-700 hover:underline font-semibold">Humiflor Soluție Nutritivă pentru Plante de Grădină</a> sau <a href="/produs/14" class="text-botanic-700 hover:underline font-semibold">Nutrisol Plante de Grădină</a> susține formarea bobocilor și rezistența la secetă.</p>'
        )
    },
    {
        'slug': 'arbusti',
        'name': 'Arbusti',
        'display_name': 'Arbuști',
        'title': 'Arbuști Ornamentali pentru Grădină și Gard Viu',
        'short_desc': 'Arbuști decorativi cu flori parfumate sau frunziș persistent și căzător, ideali pentru garduri vii, grupuri peisagistice și exemplare solitare.',
        'long_desc_html': (
            '<p><strong>Arbuștii ornamentali</strong> oferă volum, structură arhitecturală și culoare grădinii din primăvară până toamna târziu. Această categorie include atât arbuști cu înflorire spectaculoasă (<em>Hortensia, Hibiscus syriacus, Forsythia, Liliac, Magnolie arbustivă, Iasomie de grădină, Spiraea, Weigela, Rododendron, Trandafiri</em>), cât și specii pentru garduri vii și borduri verzi (<em>Buxus, Ligustrum, Berberis, Euonymus, Cotoneaster</em>).</p>'
            '<h3>Plantarea și nutriția arbuștilor decorativi</h3>'
            '<p>La plantarea arbuștilor în grădină, groapa de plantare se completează în proporție de 30–50% cu substrat nutritiv pe bază de turbă (<a href="/produs/4" class="text-botanic-700 hover:underline font-semibold">Florasol</a>, <a href="/produs/7" class="text-botanic-700 hover:underline font-semibold">Humiflor</a> sau <a href="/produs/20" class="text-botanic-700 hover:underline font-semibold">Plantasol Universal</a>), iar pentru speciile acidofile (hortensii, azalee, rododendroni) se utilizează îngrășăminte cu reacție acidă, precum <a href="/produs/26" class="text-botanic-700 hover:underline font-semibold">Vitaflora Soluție Nutritivă pentru Conifere și Rododendroni</a>.</p>'
        )
    },
    {
        'slug': 'conifere',
        'name': 'Conifere',
        'display_name': 'Conifere',
        'title': 'Conifere și Rășinoase Ornamentale',
        'short_desc': 'Arbori și arbuști rășinoși veșnic verzi (Tuia, Ienupăr, Molid, Pin, Tisă, Chiparos) pentru decor permanent în toate cele 4 anotimpuri.',
        'long_desc_html': (
            '<p><strong>Coniferele ornamentale</strong> asigură culoare și intimitate în grădină pe tot parcursul anului, inclusiv în timpul iernii. De la garduri vii compacte din <em>Thuja occidentalis Smaragd</em> sau <em>Brabant</em>, până la forme târâtoare și columnare de <em>Juniperus (Ienupăr), Picea (Molid argintiu și conic), Pinus mugo (Jneapăn), Taxus (Tisă)</em> și <em>Chamaecyparis</em>, rășinoasele sunt esențiale în amenajările peisagistice moderne.</p>'
            '<h3>Prevenirea brunificării acelor la conifere</h3>'
            '<p>Coniferele preferă solurile ușor acide, bine drenate, și au o nevoie ridicată de magneziu și microelemente. Pentru prevenirea și oprirea îngălbenirii sau brunificării acelor, se recomandă fertilizarea din aprilie până în august cu <a href="/produs/26" class="text-botanic-700 hover:underline font-semibold">Vitaflora Soluție Nutritivă pentru Conifere și Rododendroni</a>, bogată în magneziu și cu reacție ușor acidă.</p>'
        )
    },
    {
        'slug': 'arbori',
        'name': 'Arbori',
        'display_name': 'Arbori',
        'title': 'Arbori Ornamentali și de Aliniament',
        'short_desc': 'Arbori foioși decorativi prin port, coroană, flori de primăvară sau coloritul spectaculos al frunzișului de toamnă.',
        'long_desc_html': (
            '<p><strong>Arborii ornamentali</strong> creează umbră, microclimat plăcut și puncte focale verticale în grădinile medii și mari. În catalogul A–Z regăsiți specii apreciate precum <em>Arțarul japonez (Acer palmatum), Magnolia, Catalpa, Paulownia, Albizia (Arborele de mătase), Mesteacănul, Salcia plângătoare și Prunus-ul ornamental</em>.</p>'
            '<h3>Sfaturi pentru plantarea și înrădăcinarea arborilor</h3>'
            '<p>În primii 2–3 ani de la plantare, dezvoltarea viguroasă a sistemului radicular este decisivă. Amestecarea pământului din groapa de plantare cu substrat organic <a href="/produs/4" class="text-botanic-700 hover:underline font-semibold">Florasol</a>, <a href="/produs/7" class="text-botanic-700 hover:underline font-semibold">Humiflor</a> sau <a href="/produs/20" class="text-botanic-700 hover:underline font-semibold">Plantasol Universal</a> și fertilizarea cu <a href="/produs/14" class="text-botanic-700 hover:underline font-semibold">Nutrisol Soluție Nutritivă pentru Plante de Grădină</a> asigură prinderea sigură a arborilor tineri.</p>'
        )
    },
    {
        'slug': 'plante-de-balcon-si-terase',
        'name': 'Plante de balcon si terase',
        'display_name': 'Plante de balcon și terase',
        'title': 'Plante de Balcon, Terase și Jardiniere',
        'short_desc': 'Flori curgătoare și de ghiveci cu înflorire abundentă (Mușcate, Petunii, Surfinii) pentru decorarea balcoanelor și teraselor însorite.',
        'long_desc_html': (
            '<p><strong>Plantele de balcon și terasă</strong> transformă pervazurile și balustradele în adevărate cascade de flori din luna mai până la primele brume de toamnă. Speciile vedetă — <em>Mușcatele zonale și curgătoare (Pelargonium), Petuniile, Surfiniile, Fucsiile, Verbenele și Begoniile</em> — au o creștere rapidă și un consum ridicat de apă și minerale.</p>'
            '<h3>Substratul și fertilizarea pentru o înflorire continuă pe balcon</h3>'
            '<p>Pentru plantarea în jardiniere se recomandă <a href="/produs/12" class="text-botanic-700 hover:underline font-semibold">Nutrisol Pământ de flori pentru Mușcate și Plante de Balcon</a>, iar pentru susținerea valurilor continue de flori, administrarea săptămânală de <a href="/produs/5" class="text-botanic-700 hover:underline font-semibold">Florasol</a>, <a href="/produs/15" class="text-botanic-700 hover:underline font-semibold">Nutrisol</a>, <a href="/produs/8" class="text-botanic-700 hover:underline font-semibold">Humiflor</a> sau <a href="/produs/28" class="text-botanic-700 hover:underline font-semibold">Vitaflora Soluție Nutritivă pentru Mușcate și Plante de Balcon</a> ori <a href="/produs/22" class="text-botanic-700 hover:underline font-semibold">Vitaflora pentru Plante Curgătoare</a> (îmbogățită cu fier contra clorozei).</p>'
        )
    },
    {
        'slug': 'anuale',
        'name': 'Anuale',
        'display_name': 'Anuale',
        'title': 'Plante Floricole Anuale și Bienale',
        'short_desc': 'Flori de grădină și răsaduri cu înflorire neîntreruptă pe durata unui sezon, ideale pentru ronduri, borduri și ghivece.',
        'long_desc_html': (
            '<p><strong>Plantele anuale</strong> își parcurg întregul ciclu vegetativ într-un singur sezon, răsplătind grădinarii cu o explozie de culoare din primăvară până toamna târziu. Sunt ideale pentru umplerea spațiilor dintre arbuști și perene, pentru borduri florale și ghivece decorative.</p>'
            '<h3>Îngrijire și stimulare a înfloririi</h3>'
            '<p>Plantate într-un substrat afânat (<a href="/produs/4" class="text-botanic-700 hover:underline font-semibold">Florasol</a> sau <a href="/produs/20" class="text-botanic-700 hover:underline font-semibold">Plantasol Universal</a>) și hrănite săptămânal cu <a href="/produs/30" class="text-botanic-700 hover:underline font-semibold">Vitaflora Soluție Nutritivă pentru Plante cu Flori</a> sau <a href="/produs/32" class="text-botanic-700 hover:underline font-semibold">Vitaflora pentru Stimularea Înfloririi</a>, florile anuale își mențin aspectul compact și formează neîncetat boboci noi.</p>'
        )
    },
    {
        'slug': 'cactusi-si-plante-suculente',
        'name': 'Cactusi si plante suculente',
        'display_name': 'Cactuși și plante suculente',
        'title': 'Cactuși și Plante Suculente de Interior',
        'short_desc': 'Cactuși globulari, columnari și plante suculente rezistente la secetă (Aloe, Agave, Crassula, Echeveria, Haworthia, Lithops, Opuntia, Sansevieria, Schlumbergera).',
        'long_desc_html': (
            '<p>Categoria <strong>Cactuși și plante suculente</strong> reunește specii fascinante, adaptate la medii aride și semiaride, care stochează apa în tulpini sau frunze cărnoase (<em>Echinocactus, Opuntia, Mammillaria, Gymnocalycium, Aloe vera, Agave, Crassula ovata, Echeveria, Haworthia, Lithops, Sansevieria, Schlumbergera, Rhipsalis, Aeonium, Ceropegia, Curio rowleyanus, Euphorbia trigona și milii</em>).</p>'
            '<h3>Lumină, substrat permeabil și fertilizare specifică pentru cactuși și suculente</h3>'
            '<p>Majoritatea cactușilor și suculentelor iubesc lumina naturală abundentă și udările cumpătate, permițând uscarea completă a substratului între udări. Pentru plantare se folosește un substrat mineral foarte aerat (amestec pe bază de turbă <a href="/produs/4" class="text-botanic-700 hover:underline font-semibold">Florasol</a> / <a href="/produs/7" class="text-botanic-700 hover:underline font-semibold">Humiflor</a> / <a href="/produs/18" class="text-botanic-700 hover:underline font-semibold">Nutrisol</a> îmbogățit cu nisip grosier sau perlit pentru drenaj rapid), iar din primăvară până la sfârșitul verii se recomandă fertilizarea lunară cu <a href="/produs/24" class="text-botanic-700 hover:underline font-semibold">Vitaflora Soluție Nutritivă pentru Cactuși și Suculente</a> (formulă echilibrată cu azot redus și potasiu ridicat).</p>'
        )
    },
    {
        'slug': 'legume-si-plante-aromatice',
        'name': 'Legume si plante aromatice',
        'display_name': 'Legume și plante aromatice',
        'title': 'Legume de Grădină, Fructe de Pădure și Plante Aromatice',
        'short_desc': 'Ghid complet pentru cultivarea legumelor în grădină și straturi înălțate (roșii, ardei, castraveți, căpșuni) și a plantelor aromatice la ghiveci (busuioc, rozmarin, mentă, cimbru, pătrunjel).',
        'long_desc_html': (
            '<p>Categoria <strong>Legume și plante aromatice</strong> reunește 35 dintre cele mai apreciate legume de grădină, bace și ierburi culinare (<em>Roșii, Ardei, Castraveți, Dovlecei, Căpșuni, Morcovi, Salată verde, Ceapă, Usturoi, Fasole, Mazăre, Busuioc, Mentă, Rozmarin, Cimbru, Pătrunjel, Mărar, Leuștean, Salvie, Lavandă</em>), adaptate atât pentru straturi înălțate și grădini familiale, cât și pentru balcoane și terase însorite.</p>'
            '<h3>Substratul și nutriția pentru recolte sănătoase și aromate</h3>'
            '<p>Pentru răsaduri viguroase, legume în straturi înălțate și căpșuni la ghiveci se recomandă <a href="/produs/19" class="text-botanic-700 hover:underline font-semibold">Nutrisol Pământ pentru Plante de Grădină și Straturi Înălțate</a> sau <a href="/produs/4" class="text-botanic-700 hover:underline font-semibold">Florasol</a> / <a href="/produs/7" class="text-botanic-700 hover:underline font-semibold">Humiflor</a> / <a href="/produs/20" class="text-botanic-700 hover:underline font-semibold">Plantasol Amestec turbă Universal</a>. În perioada de creștere și fructificare, fertilizarea regulată cu <a href="/produs/25" class="text-botanic-700 hover:underline font-semibold">Vitaflora Soluție Nutritivă pentru Căpșuni și Legume</a> și <a href="/produs/14" class="text-botanic-700 hover:underline font-semibold">Nutrisol</a> / <a href="/produs/10" class="text-botanic-700 hover:underline font-semibold">Humiflor Plante de Grădină</a> susține gustul autentic și rezistența naturală a culturilor.</p>'
        )
    }
]


# Context processor for global template variables
@app.context_processor
def inject_globals():
    articles = load_json('articles.json')
    products = load_json('products.json')
    about = load_json('about.json')
    plants = load_json('plants.json')
    total_catalog_plants = len(plants) if isinstance(plants, list) else 468
    plants_count_badge = str(total_catalog_plants)
    
    # Calculate categories with dynamic counts
    category_counts = {}
    for a in articles:
        cat = (a.get('category') or 'Diverse').strip()
        if cat:
            category_counts[cat] = category_counts.get(cat, 0) + 1
    
    # Sort categories with primary ones first
    priority = [
        'Plante de interior', 'Plante de exterior', 'Intretinere', 
        'Amenajari', 'Fertilizant', 'Turba', 'Fructe', 
        'Doctorul gradinii', 'Gradina', 'Aranjamente florale', 
        'Seminte', 'Sisteme de irigatie', 'Accesorii'
    ]
    sorted_categories = []
    for cat in priority:
        if cat in category_counts:
            sorted_categories.append({'name': cat, 'count': category_counts[cat]})
    for cat, count in category_counts.items():
        if cat not in priority:
            sorted_categories.append({'name': cat, 'count': count})

    # Current month
    now = datetime.datetime.now()
    month_names = {
        1: 'Ianuarie', 2: 'Februarie', 3: 'Martie', 4: 'Aprilie',
        5: 'Mai', 6: 'Iunie', 7: 'Iulie', 8: 'August',
        9: 'Septembrie', 10: 'Octombrie', 11: 'Noiembrie', 12: 'Decembrie'
    }

    # Showcase images from import_produse/termek_bemutato
    showcase_items = []
    if os.path.exists(SHOWCASE_DIR):
        for f in sorted(os.listdir(SHOWCASE_DIR)):
            if allowed_file(f):
                clean_title = f.rsplit('.', 1)[0].replace('_', ' ').replace('-', ' ').title()
                showcase_items.append({
                    'image_url': f"/showcase_img/{f}",
                    'title': clean_title,
                    'desc': 'Demonstrație & utilizare practică în grădinărit.'
                })
    if not showcase_items:
        showcase_items = [
            {
                'image_url': '/static/images/external/fallback-garden-600.webp',
                'title': 'Nutriție Avansată Vitaflora',
                'desc': 'Eficiență dovedită pentru plante decorative și citrice viguroase.'
            },
            {
                'image_url': '/static/images/external/fallback-garden-600.webp',
                'title': 'Substraturi Profesionale Florimo',
                'desc': 'Amestec de turbă cu pH controlat și calitate superioară certificată.'
            },
            {
                'image_url': '/static/images/external/fallback-botanic-3.webp',
                'title': 'Protecție Fitocontrol Planto',
                'desc': 'Combaterea ecologică și eficientă a insectelor și paraziților.'
            }
        ]

    # Shuffle products and showcase items with constraint-based rotation
    # Rule 1: All products appear once before any repeats.
    # Rule 2: Vitaflora Solutie Nutritiva never appears consecutively unless no other products remain.
    sidebar_prods = shuffle_products_with_constraints(products)

    sc_items = list(showcase_items)
    random.shuffle(sc_items)

    social = load_json('social.json')
    if not social:
        social = {
            'enabled': True,
            'title': 'Urmărește-ne pe Social Media',
            'subtitle': 'Inspirație, noutăți și sfaturi practice pentru plante și grădinărit.',
            'facebook_enabled': True,
            'facebook_url': 'https://www.facebook.com/planteonline.ro',
            'instagram_enabled': True,
            'instagram_url': 'https://www.instagram.com/planteonline.ro',
            'tiktok_enabled': True,
            'tiktok_url': 'https://www.tiktok.com/@planteonline.ro',
            'pinterest_enabled': True,
            'pinterest_url': 'https://www.pinterest.com/planteonline'
        }

    # Count products per menu category for dropdown badges
    prod_cat_counts = {}
    for p in products:
        mc = p.get('menu_category', 'solutii-nutritive')
        prod_cat_counts[mc] = prod_cat_counts.get(mc, 0) + 1
    product_menu_cats = []
    for c in PRODUCT_MENU_CATEGORIES:
        c_copy = dict(c)
        c_copy['count'] = prod_cat_counts.get(c['slug'], 0)
        product_menu_cats.append(c_copy)

    # Count plants per category for navigation & SEO category pages
    plant_cat_counts = {}
    if isinstance(plants, list):
        for pl in plants:
            pcat = (pl.get('category') or '').strip()
            if pcat:
                plant_cat_counts[pcat] = plant_cat_counts.get(pcat, 0) + 1
    plant_categories_nav = []
    for pc in PLANT_CATEGORIES_META:
        pc_copy = dict(pc)
        pc_copy['count'] = plant_cat_counts.get(pc['name'], 0)
        plant_categories_nav.append(pc_copy)

    return {
        'all_categories': sorted_categories,
        'product_menu_categories': product_menu_cats,
        'plant_categories_nav': plant_categories_nav,
        'sidebar_products': sidebar_prods,  # All products in random order for carousel
        'all_products': products,
        'showcase_items': sc_items,
        'current_year': now.year,
        'current_month_num': now.month,
        'current_month_name': month_names.get(now.month, 'Octombrie'),
        'about_meta': about,
        'social_media': social,
        'total_catalog_plants': total_catalog_plants,
        'plants_count_badge': plants_count_badge,
        'brands_meta': BRANDS_META,
        'brand_slug_for': brand_slug_for,
        'site_base_url': SITE_BASE_URL,
        'canonical_page_url': f"{SITE_BASE_URL}{request.path or '/'}"
    }


def enrich_product_card(p):
    """Enrich a product dict with descriere_scurta, short_summary and packaging_badges."""
    p_copy = dict(p)
    raw_pkg = (p.get('packaging') or '').strip()
    p_copy['packaging_badges'] = [x.strip() for x in re.split(r'[,;]', raw_pkg) if x.strip()]
    descriere_scurta = (p.get('descriere_scurta') or '').strip()
    if descriere_scurta:
        p_copy['descriere_scurta'] = descriere_scurta
        p_copy['short_summary'] = descriere_scurta
    else:
        desc = (p.get('description') or '').strip()
        first_para = desc.split('\n')[0].strip() if desc else ''
        sent_match = re.split(r'(?<=[.!?])\s+', first_para)
        first_sent = sent_match[0].strip() if sent_match and sent_match[0] else first_para
        fallback = first_sent or 'Substrat și fertilizant profesional pentru îngrijirea plantelor.'
        p_copy['descriere_scurta'] = fallback
        p_copy['short_summary'] = fallback
    return p_copy


# --- ROUTES ---

@app.route('/showcase_img/<path:filename>')
def serve_showcase_img(filename):
    safe_name = os.path.basename(filename)
    if not allowed_file(safe_name):
        abort(404)
    return send_from_directory(SHOWCASE_DIR, safe_name)

@app.route('/')
def home():
    articles = load_json('articles.json')
    calendar = load_json('calendar.json')
    plants = load_json('plants.json')
    products = load_json('products.json')

    # Selected month (defaults to current month, e.g. 10 for October)
    now = datetime.datetime.now()
    month_arg = request.args.get('luna', default=now.month, type=int)
    if month_arg < 1 or month_arg > 12:
        month_arg = now.month

    selected_calendar = calendar.get(str(month_arg), calendar.get("10", {}))
    
    # Find full calendar article if available
    calendar_article = None
    cal_art_id = selected_calendar.get('article_id', 184)
    for a in articles:
        if a['id'] == cal_art_id:
            calendar_article = a
            break

    # Featured articles
    featured_articles = articles[:6]

    # Category highlights (2 articles from interior, 2 from exterior, 2 from maintenance)
    cat_highlights = {
        'interior': [a for a in articles if 'interior' in a.get('category', '').lower()][:3],
        'exterior': [a for a in articles if 'exterior' in a.get('category', '').lower()][:3],
        'intretinere': [a for a in articles if 'intretinere' in a.get('category', '').lower() or 'fertilizant' in a.get('category', '').lower()][:3],
    }

    # Group plants by letter for interactive A-Z carousel on home page
    plants_by_letter = {}
    for p in plants:
        p_name = (p.get('name') or '').strip()
        if not p_name:
            continue
        first_char = p_name[0].upper()
        if first_char in ['Ă', 'Â']:
            first_char = 'A'
        elif first_char == 'Î':
            first_char = 'I'
        elif first_char == 'Ș':
            first_char = 'S'
        elif first_char == 'Ț':
            first_char = 'T'
        
        if first_char not in plants_by_letter:
            plants_by_letter[first_char] = []
        
        raw_desc = (p.get('description', '') or p.get('requirements', '') or 'Specie botanică decorativă cu cerințe specifice de îngrijire.').strip()
        short_desc = (raw_desc[:162] + '...') if len(raw_desc) > 165 else raw_desc
        plants_by_letter[first_char].append({
            'id': p.get('id'),
            'name': p.get('name', ''),
            'latin_name': p.get('latin_name', ''),
            'category': p.get('category', 'Plante'),
            'origin': p.get('origin', 'Global'),
            'image': p.get('images', [''])[0] if p.get('images') else '',
            'fallback_image': p.get('images', ['', ''])[1] if p.get('images') and len(p.get('images')) > 1 else '',
            'description': short_desc
        })

    import string
    all_letters = list(string.ascii_uppercase)
    active_letters = [l for l in all_letters if len(plants_by_letter.get(l, [])) > 0]
    letter_counts = {l: len(plants_by_letter.get(l, [])) for l in all_letters}
    initial_letter = 'A' if 'A' in active_letters else active_letters[0]
    initial_plants = plants_by_letter.get(initial_letter, [])[:6]

    return render_template(
        'index.html',
        selected_month=month_arg,
        calendar_info=selected_calendar,
        calendar_article=calendar_article,
        featured_articles=featured_articles,
        cat_highlights=cat_highlights,
        plants_by_letter=plants_by_letter,
        all_letters=all_letters,
        active_letters=active_letters,
        letter_counts=letter_counts,
        initial_plants=initial_plants,
        recommended_products=products
    )

@app.route('/articole')
def articles_list():
    articles = load_json('articles.json')
    category_filter = request.args.get('categorie', '').strip()
    search_query = request.args.get('q', '').strip().lower()
    
    filtered = articles
    if category_filter:
        filtered = [a for a in filtered if a.get('category', '').lower() == category_filter.lower()]
    
    if search_query:
        filtered = [
            a for a in filtered 
            if search_query in a.get('title', '').lower() or search_query in a.get('content', '').lower()
        ]
        if len(search_query) >= 2:
            record_search(search_query, target='articole', results_count=len(filtered))

    # Pagination (support both ?pagina= and ?page=)
    page = request.args.get('pagina', default=None, type=int) or request.args.get('page', default=1, type=int)
    per_page = 12
    total_articles = len(filtered)
    total_pages = (total_articles + per_page - 1) // per_page
    start = (page - 1) * per_page
    paginated = filtered[start:start + per_page]

    return render_template(
        'articles.html',
        articles=paginated,
        current_category=category_filter,
        search_query=search_query,
        page=page,
        total_pages=total_pages,
        total_articles=total_articles,
        total_all_articles=len(articles)
    )

@app.route('/articol/<int:article_id>')
def article_detail(article_id):
    articles = load_json('articles.json')
    products = load_json('products.json')
    
    target = None
    for a in articles:
        if a['id'] == article_id:
            target = a
            # Increment view count
            a['views'] = a.get('views', 0) + 1
            break
    
    if not target:
        abort(404)
    
    # Save view count increment safely
    try:
        save_json('articles.json', articles)
    except OSError:
        pass

    # Related articles
    related = [a for a in articles if a['id'] != article_id and a.get('category') == target.get('category')][:4]
    if len(related) < 4:
        related = [a for a in articles if a['id'] != article_id][:4]

    # Intelligent botanical matching for related plants and recommended products (SEO internal linking)
    plants = load_json('plants.json')
    matched_plants, matched_products = recommend_for_article(target, plants, products)

    # Parse publication date to ISO 8601 for Schema.org BlogPosting
    raw_date = target.get('date', '')
    m_date = re.match(r'(\d{1,2})\.(\d{1,2})\.(\d{4})', raw_date)
    if m_date:
        iso_date = f"{m_date.group(3)}-{int(m_date.group(2)):02d}-{int(m_date.group(1)):02d}"
    else:
        iso_date = "2026-10-20"

    return render_template(
        'article_detail.html',
        article=target,
        iso_date=iso_date,
        related_articles=related,
        related_plants=matched_plants[:4],
        recommended_products=matched_products[:3]
    )

@app.route('/plante-az')
@app.route('/plante-az/litera/<letter>')
@app.route('/plante-az/categorie/<cat_slug>')
def plants_az(letter=None, cat_slug=None):
    plants = load_json('plants.json')
    selected_letter = (letter or request.args.get('l') or request.args.get('litera') or '').upper().strip()
    search_query = request.args.get('q', '').strip().lower()
    subtype_filter = request.args.get('subtip', '').strip()

    if letter is not None and (len(selected_letter) != 1 or not ('A' <= selected_letter <= 'Z')):
        abort(404)

    # Resolve plant category from slug or subtype_filter
    active_plant_category = None
    if cat_slug:
        active_plant_category = next((c for c in PLANT_CATEGORIES_META if c['slug'] == cat_slug.lower().strip()), None)
        if not active_plant_category:
            abort(404)
        subtype_filter = active_plant_category['name']
    elif subtype_filter:
        active_plant_category = next(
            (c for c in PLANT_CATEGORIES_META if c['name'].lower() == subtype_filter.lower() or c['slug'] == subtype_filter.lower()),
            None
        )
        if active_plant_category:
            subtype_filter = active_plant_category['name']

    # Calculate letter counts across catalog
    letters = {}
    for p in plants:
        l = p.get('letter', 'A').upper()
        letters[l] = letters.get(l, 0) + 1

    filtered = list(plants)
    if subtype_filter:
        filtered = [p for p in filtered if p.get('category', '').lower() == subtype_filter.lower()]
        if not selected_letter:
            selected_letter = 'ALL'

    if search_query:
        selected_letter = 'ALL'
        filtered = [
            p for p in filtered
            if search_query in p.get('name', '').lower()
            or search_query in p.get('latin_name', '').lower()
            or search_query in p.get('origin', '').lower()
            or search_query in p.get('category', '').lower()
        ]
        if len(search_query) >= 2:
            record_search(search_query, target='plante', results_count=len(filtered))

    if selected_letter and selected_letter != 'ALL':
        filtered = [p for p in filtered if p.get('letter', '').upper() == selected_letter]
    elif not selected_letter and not search_query and not subtype_filter:
        # Default to letter 'A' if no search or filter
        selected_letter = 'A'
        filtered = [p for p in filtered if p.get('letter', '').upper() == 'A']

    # Pagination (support both ?pagina= and ?page=)
    page = request.args.get('pagina', default=None, type=int) or request.args.get('page', default=1, type=int)
    per_page = 24
    total_plants = len(filtered)
    total_pages = max(1, (total_plants + per_page - 1) // per_page)
    if page < 1:
        page = 1
    elif page > total_pages:
        page = total_pages
    start = (page - 1) * per_page
    paginated = filtered[start:start + per_page]

    # Unique subtypes with their slugs
    subtypes = [c['name'] for c in PLANT_CATEGORIES_META]

    return render_template(
        'plants_az.html',
        plants=paginated,
        letters=sorted(letters.items()),
        selected_letter=selected_letter,
        search_query=search_query,
        subtypes=subtypes,
        selected_subtype=subtype_filter,
        active_plant_category=active_plant_category,
        plant_categories_meta=PLANT_CATEGORIES_META,
        page=page,
        total_pages=total_pages,
        total_plants=total_plants,
        filtered_count=total_plants,
        total_catalog_plants=len(plants)
    )

@app.route('/api/plants-search')
def serve_plants_search_json():
    plants = load_json('plants.json')
    compact_plants = []
    for p in plants:
        raw_desc = (p.get('description') or p.get('requirements') or 'Specie botanică decorativă.').strip()
        short_desc = (raw_desc[:115] + '...') if len(raw_desc) > 118 else raw_desc
        compact_plants.append({
            'id': p.get('id'),
            'name': p.get('name', ''),
            'latin_name': p.get('latin_name', ''),
            'category': p.get('category', ''),
            'origin': p.get('origin', ''),
            'letter': p.get('letter', 'A'),
            'image': p.get('images', [''])[0] if p.get('images') else '',
            'description': short_desc
        })
    return jsonify(compact_plants)

@app.route('/planta/<int:plant_id>')
def plant_detail(plant_id):
    plants = load_json('plants.json')
    products = load_json('products.json')
    prod_map = {p['id']: p for p in products}
    
    plant = next((p for p in plants if p['id'] == plant_id), None)
    if not plant:
        abort(404)
    
    # Run botanical recommendation engine
    recs = recommend_products_for_plant(plant, products)
    
    # Check if plant has specific saved recommended products
    saved_prods = []
    for rp in plant.get('recommended_products', []):
        pid = rp.get('id') if isinstance(rp, dict) else rp
        if pid in prod_map and prod_map[pid] not in saved_prods:
            saved_prods.append(prod_map[pid])

    if saved_prods:
        # Determine primary substrate and primary fertilizer from saved products or engine
        primary_substrate = next((p for p in saved_prods if 'turba' in p['name'].lower() or 'substrat' in p['name'].lower()), recs['primary_substrate'])
        if recs['primary_fertilizer'] is None:
            primary_fertilizer = None
        else:
            primary_fertilizer = next((p for p in saved_prods if 'solutie' in p['name'].lower() or 'batoane' in p['name'].lower() or 'ingrijire' in p['name'].lower()), recs['primary_fertilizer'])
        
        excluded_ids = {p['id'] for p in [primary_substrate, primary_fertilizer] if p}
        alternatives = [p for p in saved_prods if p['id'] not in excluded_ids]
        all_display_prods = [p for p in [primary_substrate, primary_fertilizer] if p] + alternatives
    else:
        primary_substrate = recs['primary_substrate']
        primary_fertilizer = recs['primary_fertilizer']
        alternatives = recs['alternatives']
        all_display_prods = [p for p in [primary_substrate, primary_fertilizer] if p] + alternatives

    # Recommended articles for this plant
    recommended_articles = plant.get('recommended_articles')
    if not recommended_articles:
        try:
            from knowledge_base import get_recommended_articles_for_plant
            recommended_articles = get_recommended_articles_for_plant(plant)
        except Exception:
            recommended_articles = []

    # Similar plants
    similar = [p for p in plants if p['id'] != plant_id and p.get('category') == plant.get('category')][:4]

    # Resolve plant category meta for breadcrumb link
    plant_cat_meta = next((c for c in PLANT_CATEGORIES_META if c['name'].lower() == (plant.get('category') or '').lower()), None)

    # Resolve photo attribution credit for primary image (CC BY / CC BY-SA / GFDL compliance)
    all_credits = load_json('image_credits.json') or {}
    primary_img = (plant.get('images') or [None])[0]
    primary_photo_credit = all_credits.get(primary_img) if primary_img else None
    if primary_photo_credit:
        lic_low = (primary_photo_credit.get('license') or '').lower()
        if 'cc0' in lic_low or 'public domain' in lic_low or lic_low == 'pd':
            primary_photo_credit = None

    return render_template(
        'plant_detail.html',
        plant=plant,
        plant_cat_meta=plant_cat_meta,
        primary_photo_credit=primary_photo_credit,
        primary_substrate=primary_substrate,
        primary_fertilizer=primary_fertilizer,
        alternatives=alternatives,
        recommended_products=all_display_prods,
        recommended_articles=recommended_articles,
        similar_plants=similar
    )

# Contextual species patterns (regex -> search key in plants.json) for Calendarul Grădinarului
CALENDAR_SPECIES_PATTERNS = [
    (r'\b(trandafir(?:i|ii|ilor|ul)?)\b', 'rosa'),
    (r'\b(hortensi(?:e|a|i|ile|ilor)?)\b', 'hydrangea'),
    (r'\b(leandr(?:u|ul|i|ii|ilor)?)\b', 'nerium oleander'),
    (r'\b(l[ăa]m[âa]i(?:ul|i|ilor)?)\b', 'citrus'),
    (r'\b(mu[șs]cat(?:[ăa]|e|ele|elor)?)\b', 'pelargonium'),
    (r'\b(m[ăa]slin(?:ul|i|ii|ilor)?)\b', 'olea europaea'),
    (r'\b(cr[ăa]ciuni[țt](?:[ăa]|a|e|ele)?|schlumbergera)\b', 'schlumbergera'),
    (r'\b(poinsetti(?:a|e)|steaua cr[ăa]ciunului)\b', 'euphorbia pulcherrima'),
    (r'\b(orhide(?:e|ea|i|ile|ilor)?|phalaenopsis)\b', 'phalaenopsis'),
    (r'\b(lavand(?:[ăa]|a|ei)|lev[ăa]n[țt]ic[ăa])\b', 'lavandula'),
    (r'\b(bujor(?:i|ii|ul|ilor)?)\b', 'paeonia'),
    (r'\b(azale(?:e|ea|i|ile)?)\b', 'rhododendron'),
    (r'\b(cameli(?:e|a|i|ile)?)\b', 'camellia'),
    (r'\b(ficus(?:ul|i|ii)?)\b', 'ficus benjamina'),
    (r'\b(ciclamen(?:ul|i|ii)?)\b', 'cyclamen'),
    (r'\b(begoni(?:e|a|i|ile)?)\b', 'begonia'),
    (r'\b(petuni(?:e|a|i|ile)?)\b', 'petunia'),
    (r'\b(ro[șs]i(?:e|i|ile)|tomat(?:e|ele))\b', 'solanum lycopersicum'),
    (r'\b(ardei(?:ul|i)?)\b', 'capsicum annuum'),
    (r'\b(c[ăa]p[șs]un(?:i|ii|ul)?)\b', 'fragaria'),
    (r'\b(busuioc(?:ul)?)\b', 'ocimum basilicum'),
    (r'\b(rozmarin(?:ul)?)\b', 'salvia rosmarinus'),
    (r'\b(salvi(?:e|a))\b', 'salvia officinalis'),
    (r'\b(cimbr(?:u|ul|i[șs]or))\b', 'thymus vulgaris'),
    (r'\b(lale(?:a|le|lele|lelor))\b', 'tulipa'),
    (r'\b(magnoli(?:e|a|i|ile)?)\b', 'magnolia'),
    (r'\b(clemati(?:s|te|ta))\b', 'clematis'),
    (r'\b(ieder(?:[ăa]|a))\b', 'hedera'),
    (r'\b(glicin(?:[ăa]|a|e))\b', 'wisteria'),
    (r'\b(rododendron(?:i|ii|ul)?)\b', 'rhododendron'),
    (r'\b(hibiscus(?:ul)?)\b', 'hibiscus'),
    (r'\b(amaryllis|hippeastrum)\b', 'hippeastrum'),
    (r'\b(clivi(?:a|e))\b', 'clivia'),
    (r'\b(gardeni(?:a|e|i))\b', 'gardenia'),
    (r'\b(yucca)\b', 'yucca'),
    (r'\b(dracaen(?:a|e)|dracen(?:a|e))\b', 'dracaena'),
    (r'\b(monster(?:a|e))\b', 'monstera'),
    (r'\b(spatifilum|spathiphyllum)\b', 'spathiphyllum'),
    (r'\b(cactu[șs](?:i|ii|ul)?)\b', 'echinocactus'),
    (r'\b(tuia|thuja)\b', 'thuja'),
    (r'\b(ienup[ăa]r(?:ul|i)?)\b', 'juniperus'),
    (r'\b(castrave(?:te|ți|ții))\b', 'cucumis sativus'),
    (r'\b(dovlece(?:l|i|ii))\b', 'cucurbita pepo'),
    (r'\b(morcov(?:i|ii|ul)?)\b', 'daucus carota'),
    (r'\b(salat[ăa] verde)\b', 'lactuca sativa'),
    (r'\b(maz[ăa]re)\b', 'pisum sativum'),
    (r'\b(fasole)\b', 'phaseolus vulgaris'),
    (r'\b(ment[ăa])\b', 'mentha'),
    (r'\b(p[ăa]trunjel)\b', 'petroselinum'),
    (r'\b(m[ăa]rar)\b', 'anethum graveolens'),
]

def _norm_ro_text(s):
    s = (s or '').lower()
    for a, b in [('ă','a'),('â','a'),('î','i'),('ș','s'),('ț','t'),('ş','s'),('ţ','t')]:
        s = s.replace(a, b)
    return s

def link_species_in_calendar_html(html_str, plants):
    """Contextually link first mention of recognized species in calendar HTML to /planta/<id>."""
    if not html_str:
        return ''
    # Build lookup from search key -> plant dict
    key_to_plant = {}
    for _, key in CALENDAR_SPECIES_PATTERNS:
        if key in key_to_plant:
            continue
        for p in plants:
            hay = _norm_ro_text((p.get('latin_name') or '') + ' ' + (p.get('name') or ''))
            if key in hay:
                key_to_plant[key] = p
                break

    linked_pids = set()
    # Split HTML into tags and text segments so we never alter inside tags or existing <a> elements
    tokens = re.split(r'(<[^>]+>)', html_str)
    for pat_str, key in CALENDAR_SPECIES_PATTERNS:
        plant = key_to_plant.get(key)
        if not plant or plant['id'] in linked_pids:
            continue
        pat = re.compile(pat_str, re.IGNORECASE)
        p_url = url_for('plant_detail', plant_id=plant['id'])
        p_title = escape(plant.get('name', ''))
        in_anchor = False
        replaced_this = False
        for i, tok in enumerate(tokens):
            if tok.startswith('<'):
                tl = tok.lower()
                if tl.startswith('<a ') or tl == '<a>':
                    in_anchor = True
                elif tl.startswith('</a'):
                    in_anchor = False
                continue
            if in_anchor or replaced_this:
                continue
            if pat.search(tok):
                tokens[i] = pat.sub(
                    lambda m: f'<a href="{p_url}" title="Vezi fișa plantei: {p_title}" class="text-botanic-700 font-semibold underline decoration-botanic-300 hover:text-botanic-900 transition-colors">{m.group(0)}</a>',
                    tok,
                    count=1
                )
                linked_pids.add(plant['id'])
                replaced_this = True
                break
    return ''.join(tokens)

@app.route('/calendar')
@app.route('/calendar/luna/<int:luna>')
def calendar_view(luna=None):
    calendar = load_json('calendar.json')
    articles = load_json('articles.json')
    plants = load_json('plants.json')
    
    now = datetime.datetime.now()
    if luna is not None:
        if luna < 1 or luna > 12:
            abort(404)
        selected_month = luna
    else:
        selected_month = request.args.get('luna', default=now.month, type=int)
        if selected_month < 1 or selected_month > 12:
            selected_month = now.month

    selected_info = dict(calendar.get(str(selected_month), calendar.get("10", {})))
    if not selected_info.get('season'):
        _season_map = {
            12: 'Iarna', 1: 'Iarna', 2: 'Iarna',
            3: 'Primăvara', 4: 'Primăvara', 5: 'Primăvara',
            6: 'Vara', 7: 'Vara', 8: 'Vara',
            9: 'Toamna', 10: 'Toamna', 11: 'Toamna',
        }
        selected_info['season'] = _season_map.get(selected_month, '')
    
    # Find corresponding full article
    art_id = selected_info.get('article_id', 184)
    cal_article = next((a for a in articles if a['id'] == art_id), None)

    # 1. Contextually link species mentioned inside "Ghidul Complet al Lunii ..."
    raw_full_html = format_article_filter(selected_info.get('full_content', ''))
    calendar_full_html = link_species_in_calendar_html(raw_full_html, plants)

    # 2. Match relevant articles for this month (6 cards)
    month_text_norm = _norm_ro_text(
        ' '.join([
            selected_info.get('month_name', ''),
            selected_info.get('season', ''),
            selected_info.get('title', ''),
            selected_info.get('subtitle', ''),
            ' '.join(selected_info.get('exterior_advice', []) or []),
            ' '.join(selected_info.get('interior_advice', []) or []),
            (selected_info.get('full_content') or '')[:1200]
        ])
    )
    season_kw_map = {
        1: ['iarna', 'ger', 'repaus', 'interior', 'apartament', 'orhidee', 'cactus', 'udare'],
        2: ['iarna', 'rasad', 'seminte', 'taieri', 'pomi', 'interior', 'fertiliz', 'primavara'],
        3: ['primavara', 'semanat', 'plantare', 'taieri', 'gazon', 'trandafir', 'legume', 'fertiliz'],
        4: ['primavara', 'plantare', 'gazon', 'trandafir', 'muscat', 'balcon', 'substrat', 'fertiliz'],
        5: ['primavara', 'balcon', 'muscat', 'petuni', 'legume', 'rosii', 'capsun', 'udare', 'ingrasamant'],
        6: ['vara', 'udare', 'fertiliz', 'inflorire', 'balcon', 'daunatori', 'boli', 'trandafir'],
        7: ['vara', 'canicula', 'udare', 'tundere', 'daunatori', 'gazon', 'legume', 'balcon'],
        8: ['vara', 'toamna', 'butas', 'bulbi', 'capsun', 'udare', 'fertiliz', 'gazon'],
        9: ['toamna', 'bulbi', 'plantare', 'gazon', 'iernat', 'apartament', 'arbusti'],
        10: ['toamna', 'plantare', 'bulbi', 'inghet', 'protejare', 'iernat', 'trandafir', 'conifere'],
        11: ['toamna', 'iarna', 'inghet', 'mulcire', 'protejare', 'interior', 'apartament', 'repaus'],
        12: ['iarna', 'craciun', 'poinsettia', 'schlumbergera', 'orhidee', 'interior', 'apartament', 'umiditate'],
    }
    m_kws = season_kw_map.get(selected_month, ['gradina', 'plante', 'ingrijire'])
    scored_articles = []
    for a in articles:
        if a.get('id') == art_id:
            continue
        a_title_n = _norm_ro_text(a.get('title', ''))
        a_cat_n = _norm_ro_text(a.get('category', ''))
        a_body_n = _norm_ro_text((a.get('content') or '')[:600])
        score = 0
        m_name_n = _norm_ro_text(selected_info.get('month_name', ''))
        if m_name_n and m_name_n in a_title_n:
            score += 8
        for kw in m_kws:
            if kw in a_title_n:
                score += 4
            elif kw in a_cat_n:
                score += 2
            elif kw in a_body_n:
                score += 1
        if score > 0:
            scored_articles.append((score, a))
    scored_articles.sort(key=lambda x: (-x[0], x[1].get('id', 0)))
    recommended_calendar_articles = [a for _, a in scored_articles[:6]]

    # 3. Group all 9 official categories into Interior & Balcon vs Exterior & Grădină + pick relevant species
    plant_cat_counts = {}
    for p in plants:
        c = (p.get('category') or '').strip()
        plant_cat_counts[c] = plant_cat_counts.get(c, 0) + 1

    interior_slugs = {'plante-de-apartament', 'cactusi-si-plante-suculente', 'plante-de-balcon-si-terase'}
    interior_categories = []
    exterior_categories = []
    for pc in PLANT_CATEGORIES_META:
        item = dict(pc)
        item['count'] = plant_cat_counts.get(pc['name'], 0)
        if pc['slug'] in interior_slugs:
            interior_categories.append(item)
        else:
            exterior_categories.append(item)

    interior_cat_names = {c['name'] for c in interior_categories}
    int_plants_scored = []
    ext_plants_scored = []
    for p in plants:
        p_norm = _norm_ro_text((p.get('name') or '') + ' ' + (p.get('latin_name') or ''))
        p_desc_n = _norm_ro_text((p.get('description') or '') + ' ' + (p.get('requirements') or ''))
        score = 0
        # Check if plant name token appears directly in this month's text
        first_word = p_norm.split()[0] if p_norm.split() else ''
        if len(first_word) >= 5 and first_word in month_text_norm:
            score += 6
        for kw in m_kws:
            if kw in p_norm:
                score += 4
            elif kw in p_desc_n:
                score += 1
        # Deterministic month-based rotation tie-breaker so each month highlights fresh species
        tie = (p.get('id', 0) * 31 + selected_month * 17) % 97
        if p.get('category') in interior_cat_names:
            int_plants_scored.append((score, tie, p))
        else:
            ext_plants_scored.append((score, tie, p))

    int_plants_scored.sort(key=lambda x: (-x[0], x[1]))
    ext_plants_scored.sort(key=lambda x: (-x[0], x[1]))

    def _get_genus(plant_dict):
        raw = (plant_dict.get('latin_name') or plant_dict.get('name') or '').strip()
        raw = re.sub(r'^[×x]\s+', '', raw, flags=re.IGNORECASE)
        m = re.match(r'([A-Za-z]+)', raw)
        return m.group(1).lower() if m else f"id_{plant_dict.get('id')}"

    def _select_diverse_plants(scored_list, cat_order, limit=8, global_used_ids=None):
        if global_used_ids is None:
            global_used_ids = set()
        selected = []
        used_genera = set()
        # Round-robin across categories first so every category in the group is represented
        by_cat = {c: [] for c in cat_order}
        for _, _, pl in scored_list:
            c = pl.get('category', '')
            if c in by_cat:
                by_cat[c].append(pl)

        # Rotate starting category per month for seasonal variety
        rot = selected_month % max(1, len(cat_order))
        ordered_cats = cat_order[rot:] + cat_order[:rot]

        made_progress = True
        while len(selected) < limit and made_progress:
            made_progress = False
            for c in ordered_cats:
                if len(selected) >= limit:
                    break
                for pl in by_cat[c]:
                    pid = pl.get('id')
                    g = _get_genus(pl)
                    if pid not in global_used_ids and g not in used_genera:
                        selected.append(pl)
                        global_used_ids.add(pid)
                        used_genera.add(g)
                        made_progress = True
                        break
        return selected

    global_used_plant_ids = set()
    ext_cat_order = [c['name'] for c in exterior_categories]
    int_cat_order = [c['name'] for c in interior_categories]
    calendar_exterior_plants = _select_diverse_plants(ext_plants_scored, ext_cat_order, limit=8, global_used_ids=global_used_plant_ids)
    calendar_interior_plants = _select_diverse_plants(int_plants_scored, int_cat_order, limit=8, global_used_ids=global_used_plant_ids)

    return render_template(
        'calendar.html',
        calendar=calendar,
        selected_month=selected_month,
        current_info=selected_info,
        article=cal_article,
        calendar_full_html=calendar_full_html,
        recommended_calendar_articles=recommended_calendar_articles,
        interior_categories=interior_categories,
        exterior_categories=exterior_categories,
        calendar_interior_plants=calendar_interior_plants,
        calendar_exterior_plants=calendar_exterior_plants,
    )

@app.route('/produse')
@app.route('/produse/categorie/<cat_slug>')
def products_view(cat_slug=None):
    products = load_json('products.json')
    selected_cat_slug = (cat_slug or request.args.get('categorie') or '').strip().lower()
    valid_slugs = [c['slug'] for c in PRODUCT_MENU_CATEGORIES]
    if cat_slug is not None and selected_cat_slug not in valid_slugs:
        abort(404)
    if selected_cat_slug not in valid_slugs:
        selected_cat_slug = 'toate'

    # Sort products by sort_order
    sorted_prods = sorted(products, key=lambda x: (x.get('sort_order', 9999), x.get('id', 0)))

    # Group by category -> ordered subgroups -> products
    categories_grouped = []
    flat_products = []
    for cat_meta in PRODUCT_MENU_CATEGORIES:
        if selected_cat_slug != 'toate' and cat_meta['slug'] != selected_cat_slug:
            continue
        cat_prods = [p for p in sorted_prods if p.get('menu_category', 'solutii-nutritive') == cat_meta['slug']]
        if not cat_prods:
            continue

        subgroups = []
        subgroup_map = {}
        for p in cat_prods:
            sg_title = p.get('subgroup_title') or cat_meta['name']
            if sg_title not in subgroup_map:
                sg_obj = {'title': sg_title, 'products': []}
                subgroup_map[sg_title] = sg_obj
                subgroups.append(sg_obj)
            p_enriched = enrich_product_card(p)
            subgroup_map[sg_title]['products'].append(p_enriched)
            flat_products.append(p_enriched)

        categories_grouped.append({
            'slug': cat_meta['slug'],
            'name': cat_meta['name'],
            'icon': cat_meta['icon'],
            'description': cat_meta['description'],
            'long_description_html': cat_meta.get('long_description_html', ''),
            'total_products': len(cat_prods),
            'subgroups': subgroups
        })

    active_category_meta = next((c for c in PRODUCT_MENU_CATEGORIES if c['slug'] == selected_cat_slug), None)
    active_category_brands = []
    if active_category_meta:
        seen_b = set()
        for p in sorted_prods:
            if p.get('menu_category') == active_category_meta['slug']:
                b = (p.get('brand') or 'Florasol').strip()
                if b and b not in seen_b:
                    seen_b.add(b)
                    active_category_brands.append(b)
    else:
        seen_b = set()
        for p in sorted_prods:
            b = (p.get('brand') or 'Florasol').strip()
            if b and b not in seen_b:
                seen_b.add(b)
                active_category_brands.append(b)

    return render_template(
        'products.html',
        categories_grouped=categories_grouped,
        flat_products=flat_products,
        selected_category=selected_cat_slug,
        active_category_meta=active_category_meta,
        active_category_brands=active_category_brands,
        all_products_long_desc_html=ALL_PRODUCTS_LONG_DESC_HTML,
        all_product_categories=PRODUCT_MENU_CATEGORIES
    )

# Visually curated mapping of up to 3 distinct, matching-proportion showcase images per product ID
PRODUCT_SHOWCASE_CURATED_MAP = {
    # Humiflor Amestec turbă / Pământ de flori Universal (3 distinct 1000x730 landscape scenes)
    7: [
        'Gemini_Generated_Image_2k17442k17442k17.webp',
        'Gemini_Generated_Image_behcs5behcs5behc.webp',
        'Gemini_Generated_Image_odmek0odmek0odme.webp',
    ],
    # Humiflor Substrat pentru Orhidee (3 distinct scenes)
    11: [
        'Gemini_Generated_Image_1bq1ec1bq1ec1bq1.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-5.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i.webp',
    ],
    # Humiflor Soluție Nutritivă pentru Plante de Balcon (3 distinct portrait scenes)
    8: [
        'Gemini_Generated_Image_4ljn1q4ljn1q4ljn.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-11.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_p.webp',
    ],
    # Humiflor Soluție Nutritivă pentru Plante de Cameră (3 distinct portrait scenes)
    9: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-13.webp',
        'Gemini_Generated_Image_m06t0lm06t0lm06t.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-1.webp',
    ],
    # Humiflor Soluție Nutritivă pentru Plante de Grădină (3 distinct portrait scenes)
    10: [
        'Gemini_Generated_Image_h21w1wh21w1wh21w.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-12.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i.webp',
    ],
    # Plantasol Amestec turbă / Pământ de flori Universal (1 portrait scene)
    20: [
        'Gemini_Generated_Image_sfe8z7sfe8z7sfe8.webp',
    ],
    # Florasol range (2 distinct full-bleed portrait scenes: upright on veranda vs flat in garden)
    4: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag-1.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag.webp',
    ],
    5: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag-1.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag.webp',
    ],
    6: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag-1.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag.webp',
    ],
    33: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag-1.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_creaza_o_imag.webp',
    ],
    # Nutrisol Pământ de flori pentru Mușcate și Plante de Balcon (3 distinct full-bleed portrait scenes)
    12: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_fa_o_imagine_-5.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_fa_o_imagine_-3.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine.webp',
    ],
    # Nutrisol Soluție Nutritivă pentru Mușcate și Plante de Balcon (2 distinct full-bleed portrait scenes)
    15: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_fa_o_imagine_-5.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_fa_o_imagine_-3.webp',
    ],
    # Nutrisol Pământ de flori pentru Plante de Cameră & Soluție Nutritivă Plante de Cameră (3 distinct 730x1000 scenes)
    18: [
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine_-6.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine_-7.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine_-9.webp',
    ],
    13: [
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine_-6.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine_-7.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine_-9.webp',
    ],
    # Nutrisol Soluție de Îngrijire Ecologică a Plantelor (3 distinct full-bleed portrait scenes)
    16: [
        'WhatsApp_Image_2026-10-20_at_11.16.49_1.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-8.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_genereaza_o_imagine_-4.webp',
    ],
    # Nutrisol Soluție de Îngrijire Organică a Plantelor (3 distinct full-bleed scenes)
    17: [
        'WhatsApp_Image_2026-10-20_at_11.16.49_2.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_fa_o_imagine_-1.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-9.webp',
    ],
    # Vitaflora Soluție Nutritivă pentru Orhidee (3 distinct 1000x1000 square scenes)
    29: [
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-5.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-2.webp',
        'gemini-2-5-flash-image-preview-nano-banana-_te_rog_genereaza_o_i-6.webp',
    ],
}

def get_showcase_images_for_product(product):
    """Return up to 3 curated /showcase_img/<filename> URLs that visually feature this product."""
    pid = product.get('id')
    if pid in PRODUCT_SHOWCASE_CURATED_MAP:
        return [
            f"/showcase_img/{urllib.parse.quote(fname)}"
            for fname in PRODUCT_SHOWCASE_CURATED_MAP[pid]
            if os.path.exists(os.path.join(SHOWCASE_DIR, fname))
        ][:3]
    saved_imgs = product.get('showcase_images')
    if isinstance(saved_imgs, list) and saved_imgs:
        return saved_imgs[:3]
    return []

@app.route('/produs/<int:product_id>')
def product_detail(product_id):
    products = load_json('products.json')
    plants = load_json('plants.json')
    product = next((p for p in products if p['id'] == product_id), None)
    if not product:
        abort(404)

    product_enriched = enrich_product_card(product)
    product_showcase_images = get_showcase_images_for_product(product)

    # Matched plants that recommend this product
    matched_plants = []
    p_name_lower = product.get('name', '').lower()
    p_words = [w for w in p_name_lower.split() if len(w) >= 5 and w not in ('pentru', 'plante', 'solutie', 'substrat', 'amestec', 'universal')]
    for plant in plants:
        recs = plant.get('recommended_products', [])
        is_match = False
        for r in recs:
            rid = r.get('id') if isinstance(r, dict) else r
            rname = (r.get('name') or '').lower() if isinstance(r, dict) else ''
            if rid == product_id or (rname and p_name_lower in rname):
                is_match = True
                break
        if not is_match and p_words:
            req_text = ((plant.get('description') or '') + ' ' + (plant.get('requirements') or '')).lower()
            if any(w in req_text for w in p_words):
                is_match = True
        if is_match and plant not in matched_plants:
            matched_plants.append(plant)

    # Complementary & related products (that can be used together or are from same range)
    cat_slug = product.get('menu_category', 'pamant-flori')
    complementary = []
    # 1. Pick complementary products from other categories that work well together
    other_prods = [p for p in products if p['id'] != product_id]
    # Try matching keywords (e.g. orhidee, cactusi, muscate, citrice, trandafiri, palmieri, universal)
    spec_keywords = ['orhidee', 'cactus', 'cactuși', 'mușcate', 'muscate', 'citrice', 'trandafir', 'palmier', 'rododendron', 'conifer', 'verde', 'verzi', 'flori']
    matched_kw = [kw for kw in spec_keywords if kw in p_name_lower]
    for p in other_prods:
        pname = p.get('name', '').lower()
        if p.get('menu_category') != cat_slug and any(kw in pname for kw in matched_kw):
            complementary.append(enrich_product_card(p))
    # 2. Add a complementary care spray or fertilizer/substrate if not already included
    for target_cat in ['pamant-flori', 'solutii-nutritive', 'ingrijire-plante', 'batoane-fertilizante']:
        if target_cat != cat_slug and len(complementary) < 3:
            cand = next((p for p in other_prods if p.get('menu_category') == target_cat and p['id'] not in [x['id'] for x in complementary]), None)
            if cand:
                complementary.append(enrich_product_card(cand))
    # 3. Fill up to 6 with same-category or same-brand products
    for p in other_prods:
        if len(complementary) >= 6:
            break
        if p['id'] not in [x['id'] for x in complementary] and (p.get('menu_category') == cat_slug or p.get('brand') == product.get('brand')):
            complementary.append(enrich_product_card(p))

    cat_meta = next((c for c in PRODUCT_MENU_CATEGORIES if c['slug'] == cat_slug), None)

    return render_template(
        'product_detail.html',
        product=product_enriched,
        cat_meta=cat_meta,
        matched_plants=matched_plants[:12],
        related_products=complementary[:6],
        packaging_badges=product_enriched['packaging_badges'],
        product_showcase_images=product_showcase_images
    )


# --- BRAND PAGES (/marca/<brand_slug>) ---
BRANDS_META = [
    {
        'slug': 'florasol',
        'name': 'Florasol',
        'tagline': 'Marcă Proprie Mont Rose S.R.L.',
        'title': 'Produse Florasol – Pământ & Fertilizanți | PlanteOnline.ro',
        'meta_description': 'Descoperă gama completă Florasol: amestec de turbă universal, soluții nutritive lichide și soluții de îngrijire pentru plante de apartament, balcon și grădină.',
        'intro': 'Florasol este marca proprie a Societății Mont Rose S.R.L., dezvoltată în România din 2001. Gama reunește amestecuri profesionale de turbă cu pH optim controlat, soluții nutritive lichide și produse de îngrijire testate pentru plante de interior, balcon și grădină.'
    },
    {
        'slug': 'humiflor',
        'name': 'Humiflor',
        'tagline': 'Substraturi & Fertilizanți Profesionali',
        'title': 'Produse Humiflor – Substraturi & Nutrienți | PlanteOnline.ro',
        'meta_description': 'Explorează gama Humiflor: substrat pentru orhidee, pământ universal de flori și soluții nutritive lichide pentru plante de apartament, balcon și grădină.',
        'intro': 'Humiflor oferă substraturi speciale și soluții nutritive concentrate cu conținut echilibrat de macro- și microelemente, concepute pentru o înrădăcinare viguroasă și înflorire abundentă la plantele ornamentale de cameră, balcon și grădină.'
    },
    {
        'slug': 'nutrisol',
        'name': 'Nutrisol',
        'tagline': 'Nutriție & Protecție Ecologică',
        'title': 'Produse Nutrisol – Substraturi & Îngrijire | PlanteOnline.ro',
        'meta_description': 'Gama Nutrisol: substraturi pentru mușcate, plante de cameră și straturi înălțate, îngrășăminte lichide și soluții ecologice și organice de îngrijire.',
        'intro': 'Nutrisol combină substraturi specializate pentru mușcate, plante de apartament și straturi înălțate cu soluții nutritive lichide și tratamente ecologice și organice de îngrijire, ideale pentru grădinăritul modern și responsabil.'
    },
    {
        'slug': 'plantasol',
        'name': 'Plantasol',
        'tagline': 'Amestecuri de Turbă & Substraturi',
        'title': 'Produse Plantasol – Pământ de Flori | PlanteOnline.ro',
        'meta_description': 'Descoperă pământul de flori și amestecurile de turbă Plantasol: substrat aerat cu structură echilibrată pentru plantare și transplantare la interior și exterior.',
        'intro': 'Plantasol furnizează amestecuri universale de turbă și pământ de flori cu structură aerată și capacitate ridicată de reținere a apei, potrivite pentru plantarea și transplantarea plantelor ornamentale de interior și grădină.'
    },
    {
        'slug': 'vitaflora',
        'name': 'Vitaflora',
        'tagline': 'Îngrășăminte Lichide & Batoane Fertilizante',
        'title': 'Produse Vitaflora – Fertilizanți Plante | PlanteOnline.ro',
        'meta_description': 'Catalogul complet Vitaflora: soluții nutritive lichide dedicate (mușcate, orhidee, cactuși, conifere, legume, gazon) și batoane fertilizante cu eliberare lentă.',
        'intro': 'Vitaflora este una dintre cele mai apreciate game de fertilizanți specializați, incluzând soluții nutritive lichide formulate pe tipuri de plante (mușcate, orhidee, cactuși, conifere, căpșuni și legume, gazon) precum și batoane fertilizante practice.'
    },
]
BRANDS_BY_SLUG = {b['slug']: b for b in BRANDS_META}
BRAND_SLUG_LOOKUP = {b['name'].lower(): b['slug'] for b in BRANDS_META}

def brand_slug_for(brand_name):
    if not brand_name:
        return None
    return BRAND_SLUG_LOOKUP.get(str(brand_name).strip().lower())

@app.route('/marca/<brand_slug>')
def brand_view(brand_slug):
    brand_meta = BRANDS_BY_SLUG.get((brand_slug or '').strip().lower())
    if not brand_meta:
        abort(404)
    products = load_json('products.json')
    matched = [
        enrich_product_card(p)
        for p in products
        if (p.get('brand') or 'Florasol').strip().lower() == brand_meta['name'].lower()
    ]
    return render_template('brand.html', brand_meta=brand_meta, brand_products=matched)

@app.route('/despre-noi')
def about_view():
    about = load_json('about.json')
    products = load_json('products.json')
    return render_template('about.html', about=about, featured_products=products[:4])

# --- LEGAL & GDPR PAGES ---

@app.route('/termeni-si-conditii')
def legal_terms():
    return render_template('legal.html', page_type='termeni', page_title='Termeni și Condiții de Utilizare')

@app.route('/politica-de-confidentialitate')
def legal_privacy():
    return render_template('legal.html', page_type='confidentialitate', page_title='Politica de Confidențialitate și Protecția Datelor (GDPR)')

@app.route('/politica-cookies')
def legal_cookies():
    return render_template('legal.html', page_type='cookies', page_title='Politica de Utilizare Cookie-uri')

@app.route('/api/sidebar-products')
def api_sidebar_products_json():
    products = load_json('products.json') or []
    shuffled = shuffle_products_with_constraints(products)
    out = []
    for p in shuffled:
        p_copy = enrich_product_card(p)
        brand = p_copy.get('brand') or 'Florasol'
        out.append({
            'id': p_copy.get('id'),
            'name': p_copy.get('name', ''),
            'brand': brand,
            'brand_slug': brand_slug_for(brand),
            'packaging': p_copy.get('packaging', ''),
            'image_url': p_copy.get('image_url', ''),
            'summary': p_copy.get('descriere_scurta') or p_copy.get('short_summary') or 'Soluție eficientă pentru plante sănătoase și rezistente.',
            'is_vitaflora_solutie': bool(p_copy.get('is_vitaflora_solutie')),
        })
    resp = jsonify(out)
    resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp

@app.route('/api/plants-by-letter')
def api_plants_by_letter_json():
    plants = load_json('plants.json') or []
    plants_by_letter = {}
    for p in plants:
        l_char = (p.get('letter') or (p.get('name', 'A')[0] if p.get('name') else 'A')).upper()
        if not l_char.isalpha():
            continue
        imgs = p.get('images') or []
        raw_desc = (p.get('description') or p.get('requirements') or '').strip()
        short_desc = (raw_desc[:115] + '...') if len(raw_desc) > 118 else raw_desc
        plants_by_letter.setdefault(l_char, []).append({
            'id': p.get('id'),
            'name': p.get('name', ''),
            'latin_name': p.get('latin_name', ''),
            'category': p.get('category', ''),
            'origin': p.get('origin', ''),
            'description': short_desc,
            'image': imgs[0] if imgs else '',
            'fallback_image': imgs[1] if len(imgs) > 1 else '',
        })
    resp = jsonify(plants_by_letter)
    resp.headers['Cache-Control'] = 'public, max-age=600'
    return resp

def _build_photo_credit_rows():
    plants = load_json('plants.json') or []
    all_credits = load_json('image_credits.json') or {}
    credit_rows = []
    for p in plants:
        seen_for_plant = set()
        for img in (p.get('images') or []):
            c = all_credits.get(img)
            if not c:
                continue
            key = (c.get('author', ''), c.get('license', ''), c.get('source_url', ''))
            if key in seen_for_plant:
                continue
            seen_for_plant.add(key)
            credit_rows.append({
                'plant_id': p['id'],
                'plant_name': p.get('name', ''),
                'latin_name': p.get('latin_name', ''),
                'author': c.get('author') or 'Wikimedia Commons Contributor',
                'license': c.get('license') or 'CC BY-SA',
                'license_url': c.get('license_url') or 'https://creativecommons.org/licenses/by-sa/4.0/',
                'source': c.get('source') or 'Wikimedia Commons',
                'source_url': c.get('source_url') or 'https://commons.wikimedia.org/',
            })
    return credit_rows

@app.route('/credite-foto')
def photo_credits_view():
    credit_rows = _build_photo_credit_rows()
    initial_limit = 60
    return render_template(
        'photo_credits.html',
        credit_rows=credit_rows[:initial_limit],
        total_credited=len(credit_rows),
        initial_limit=initial_limit
    )

@app.route('/api/credite-foto')
def api_photo_credits():
    credit_rows = _build_photo_credit_rows()
    q = (request.args.get('q') or '').strip().lower()
    if q:
        credit_rows = [
            r for r in credit_rows
            if q in (r['plant_name'] or '').lower()
            or q in (r['latin_name'] or '').lower()
            or q in (r['author'] or '').lower()
            or q in (r['license'] or '').lower()
        ]
    offset = max(0, request.args.get('offset', 0, type=int))
    limit = min(200, max(1, request.args.get('limit', 80, type=int)))
    batch = credit_rows[offset:offset + limit]
    return jsonify({
        'rows': batch,
        'total': len(credit_rows),
        'has_more': (offset + len(batch)) < len(credit_rows)
    })

# --- SEO & GEO ENDPOINTS (robots.txt, sitemap.xml, llms.txt) ---

@app.route('/robots.txt')
def robots_txt():
    base_url = SITE_BASE_URL
    lines = [
        "# ============================================================================",
        "# PlanteOnline.ro - robots.txt",
        "# Politica de acces pentru motoare de căutare, asistenți AI și boți de antrenare",
        "# ============================================================================",
        "",
        "# ----------------------------------------------------------------------------",
        "# 1. Motoare de căutare consacrate - Acces complet",
        "# ----------------------------------------------------------------------------",
        "User-agent: Googlebot",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: Bingbot",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: DuckDuckBot",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: Applebot",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: Yandex",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: Baiduspider",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "# ----------------------------------------------------------------------------",
        "# 2. Motoare de răspuns AI (căutare live și citare cu sursă) - Permis",
        "# ----------------------------------------------------------------------------",
        "User-agent: OAI-SearchBot",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: ChatGPT-User",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: PerplexityBot",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: Perplexity-User",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: Claude-SearchBot",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "User-agent: Claude-User",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "# ----------------------------------------------------------------------------",
        "# 3. Boți de antrenare AI și colectare automată masivă - Blocat",
        "# ----------------------------------------------------------------------------",
        "User-agent: GPTBot",
        "Disallow: /",
        "",
        "User-agent: Google-Extended",
        "Disallow: /",
        "",
        "User-agent: ClaudeBot",
        "Disallow: /",
        "",
        "User-agent: anthropic-ai",
        "Disallow: /",
        "",
        "User-agent: Applebot-Extended",
        "Disallow: /",
        "",
        "User-agent: CCBot",
        "Disallow: /",
        "",
        "User-agent: Bytespider",
        "Disallow: /",
        "",
        "User-agent: Meta-ExternalAgent",
        "Disallow: /",
        "",
        "User-agent: FacebookBot",
        "Disallow: /",
        "",
        "User-agent: Amazonbot",
        "Disallow: /",
        "",
        "# ----------------------------------------------------------------------------",
        "# 4. Limitare de rată pentru alți boți necunoscuți (10 secunde / cerere)",
        "# ----------------------------------------------------------------------------",
        "User-agent: *",
        "Crawl-delay: 10",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/upload",
        "",
        "# ----------------------------------------------------------------------------",
        "# 5. XML Sitemap",
        "# ----------------------------------------------------------------------------",
        f"Sitemap: {base_url}/sitemap.xml",
    ]
    return Response("\n".join(lines) + "\n", mimetype="text/plain")

@app.route('/sitemap.xml')
def sitemap_xml():
    base_url = SITE_BASE_URL
    plants = load_json('plants.json')
    articles = load_json('articles.json')
    products = load_json('products.json')

    def _file_lastmod(fname, fallback="2026-12-22"):
        try:
            fp = os.path.join(DATA_DIR, fname)
            if os.path.exists(fp):
                return datetime.datetime.fromtimestamp(os.path.getmtime(fp), tz=datetime.timezone.utc).date().isoformat()
        except OSError:
            pass
        return fallback

    def _article_lastmod(art, fallback):
        raw = (art.get('date') or '').strip()
        m = re.match(r'(\d{1,2})\.(\d{1,2})\.(\d{4})', raw)
        if m:
            return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
        return fallback

    plants_mod = _file_lastmod('plants.json')
    articles_mod = _file_lastmod('articles.json')
    products_mod = _file_lastmod('products.json')
    calendar_mod = _file_lastmod('calendar.json')
    about_mod = _file_lastmod('about.json')
    site_mod = max(plants_mod, articles_mod, products_mod, calendar_mod, about_mod)

    urls = [
        (f"{base_url}/", "daily", "1.0", site_mod),
        (f"{base_url}/plante-az", "weekly", "0.9", plants_mod),
        (f"{base_url}/articole", "weekly", "0.9", articles_mod),
        (f"{base_url}/produse", "weekly", "0.9", products_mod),
        (f"{base_url}/calendar", "monthly", "0.8", calendar_mod),
        (f"{base_url}/despre-noi", "monthly", "0.7", about_mod),
        (f"{base_url}/termeni-si-conditii", "yearly", "0.5", about_mod),
        (f"{base_url}/politica-de-confidentialitate", "yearly", "0.5", about_mod),
        (f"{base_url}/politica-cookies", "yearly", "0.5", about_mod),
        (f"{base_url}/credite-foto", "monthly", "0.4", _file_lastmod('image_credits.json', plants_mod)),
    ]
    for pc in PRODUCT_MENU_CATEGORIES:
        urls.append((f"{base_url}/produse/categorie/{pc['slug']}", "weekly", "0.9", products_mod))
    for br in BRANDS_META:
        urls.append((f"{base_url}/marca/{br['slug']}", "weekly", "0.85", products_mod))
    for plc in PLANT_CATEGORIES_META:
        urls.append((f"{base_url}/plante-az/categorie/{plc['slug']}", "weekly", "0.85", plants_mod))
    letters_set = sorted(list(set([p.get('letter', 'A').upper() for p in plants if p.get('letter')])))
    for l_char in letters_set:
        urls.append((f"{base_url}/plante-az/litera/{l_char}", "monthly", "0.75", plants_mod))
    for m in range(1, 13):
        urls.append((f"{base_url}/calendar/luna/{m}", "monthly", "0.8", calendar_mod))
    for p in plants:
        pid = p.get('id')
        if pid is not None:
            urls.append((f"{base_url}/planta/{pid}", "monthly", "0.8", plants_mod))
    for a in articles:
        aid = a.get('id')
        if aid is not None:
            urls.append((f"{base_url}/articol/{aid}", "monthly", "0.7", _article_lastmod(a, articles_mod)))
    for pr in products:
        pr_id = pr.get('id')
        if pr_id is not None:
            urls.append((f"{base_url}/produs/{pr_id}", "weekly", "0.8", products_mod))

    xml_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    ]
    for loc, changefreq, priority, lastmod in urls:
        safe_loc = str(escape(loc))
        xml_parts.append(
            f"  <url><loc>{safe_loc}</loc><lastmod>{lastmod}</lastmod>"
            f"<changefreq>{changefreq}</changefreq><priority>{priority}</priority></url>"
        )
    xml_parts.append('</urlset>')
    return Response("\n".join(xml_parts), mimetype="application/xml")

@app.route('/llms.txt')
def llms_txt():
    base_url = SITE_BASE_URL
    plants = load_json('plants.json')
    articles = load_json('articles.json')
    products = load_json('products.json')
    calendar_data = load_json('calendar.json') or {}

    cat_counts = {}
    for pl in plants:
        c_name = (pl.get('category') or '').strip()
        if c_name:
            cat_counts[c_name] = cat_counts.get(c_name, 0) + 1

    lines = [
        "# PlanteOnline.ro - Enciclopedie Botanică, Calendarul Grădinarului & Produse Horticultură",
        "",
        "> Portal educațional și ghid botanic fondat în 2001 de Societatea Mont Rose S.R.L. (Jud. Mureș, România).",
        "> Producător oficial al mărcii Florasol și distribuitor al mărcilor Humiflor, Nutrisol, Plantasol, Vitaflora și Florimo.",
        f"> Documentație extinsă pentru motoare AI: [llms-full.txt]({base_url}/llms-full.txt) | [Sitemap XML]({base_url}/sitemap.xml)",
        "",
        "## Secțiuni Principale",
        f"- [Pagina Principală]({base_url}/): Indexul Plantelor A-Z, Calendarul Grădinarului, Articole Recomandate.",
        f"- [Enciclopedia Plantelor A-Z ({len(plants)} specii)]({base_url}/plante-az): Fișe botanice cu denumire științifică în latină, origine, lumină, temperatură, udare, substrat și fertilizare.",
        f"- [Calendarul Grădinarului (12 luni)]({base_url}/calendar): Lucrări lunare în grădină, balcon și apartament adaptate climei din România.",
        f"- [Articole & Ghiduri Horticultură ({len(articles)} articole)]({base_url}/articole): Sfaturi practice pentru plante de interior, exterior și protecția plantelor.",
        f"- [Produse Recomandate - Catalog Oficial ({len(products)} produse)]({base_url}/produse): Amestec turbă / Pământ de flori, Soluții Nutritive lichide, Soluții de îngrijire plante și Batoane fertilizante.",
        f"- [Despre Societatea Mont Rose S.R.L.]({base_url}/despre-noi): Istoric din 2001, mărci proprii și distribuite, contact (Jud. Mureș, România, tel. 0265-306.141, office@planteonline.ro).",
        "",
        "## Cele 9 Categorii Botanice Oficiale (Plante A-Z)",
    ]
    for pc in PLANT_CATEGORIES_META:
        c_disp = pc.get('display_name') or pc['name']
        c_cnt = cat_counts.get(pc['name'], 0)
        c_url = f"{base_url}/plante-az/categorie/{pc['slug']}"
        lines.append(f"- [{c_disp} ({c_cnt} specii)]({c_url}): {pc['short_desc']}")

    lines.append("")
    lines.append("## Calendarul Grădinarului pe 12 Luni (România)")
    month_ro = {
        1: 'Ianuarie', 2: 'Februarie', 3: 'Martie', 4: 'Aprilie',
        5: 'Mai', 6: 'Iunie', 7: 'Iulie', 8: 'August',
        9: 'Septembrie', 10: 'Octombrie', 11: 'Noiembrie', 12: 'Decembrie'
    }
    for m_num in range(1, 13):
        m_info = calendar_data.get(str(m_num), {})
        m_name = m_info.get('month_name') or month_ro[m_num]
        m_sub = m_info.get('subtitle') or m_info.get('title') or f"Lucrări horticole în luna {m_name}"
        lines.append(f"- [Luna {m_num} — {m_name}]({base_url}/calendar/luna/{m_num}): {m_sub}")

    lines.append("")
    lines.append("## Categorii de Produse Horticole")
    for pmc in PRODUCT_MENU_CATEGORIES:
        lines.append(f"- [{pmc['name']}]({base_url}/produse/categorie/{pmc['slug']}): {pmc['description']}")

    lines.append("")
    lines.append(f"## Gama de Produse Profesionale ({len(products)} produse - Substraturi, Pământ de Flori & Fertilizanți)")
    for prod in products:
        p_name = prod.get('name', '')
        p_brand = prod.get('brand', 'Florasol')
        p_desc = (prod.get('descriere_scurta') or prod.get('description') or '').replace('\n', ' ').strip()
        p_detail = f"{base_url}/produs/{prod['id']}"
        p_ext = prod.get('external_url') or "https://www.montrose.ro"
        p_pkg = f" [Ambalaje: {prod.get('packaging')}]" if prod.get('packaging') else ""
        lines.append(f"- **{p_name}** ({p_brand}){p_pkg}: {p_desc} [Fișă Produs PlanteOnline]({p_detail}) | [Comandă Magazin Oficial]({p_ext})")

    return Response("\n".join(lines) + "\n", mimetype="text/plain")


@app.route('/llms-full.txt')
def llms_full_txt():
    base_url = SITE_BASE_URL
    plants = load_json('plants.json')
    articles = load_json('articles.json')
    products = load_json('products.json')
    calendar_data = load_json('calendar.json') or {}
    about = load_json('about.json') or {}

    lines = [
        "# PlanteOnline.ro — Bază Completă de Cunoștințe Botanice și Horticole (llms-full.txt)",
        "",
        f"> Operator: {about.get('company_name', 'Societatea Mont Rose S.R.L.')} (Fondat în {about.get('founded_year', '2001')}, {about.get('address', 'Jud. Mureș, România')})",
        f"> Contact: {about.get('contact_email', 'office@planteonline.ro')} | Tel: {about.get('contact_phone', '0265-306.141')}",
        "> Mărci: Florasol (marcă proprie), Humiflor, Nutrisol, Plantasol, Vitaflora, Florimo.",
        "",
        "## 1. Ghid pe Categorii Botanice (9 Categorii Oficiale)",
    ]
    for pc in PLANT_CATEGORIES_META:
        c_disp = pc.get('display_name') or pc['name']
        clean_long = re.sub(r'<[^>]+>', ' ', pc.get('long_desc_html', '')).strip()
        clean_long = re.sub(r'\s+', ' ', clean_long)
        lines.append(f"### {c_disp} — {pc['title']} ({base_url}/plante-az/categorie/{pc['slug']})")
        lines.append(f"- Rezumat: {pc['short_desc']}")
        lines.append(f"- Ghid tehnic: {clean_long}")
        lines.append("")

    lines.append("## 2. Catalog Complet Produse Horticole (32 Produse)")
    for prod in products:
        lines.append(f"### {prod.get('name')} ({prod.get('brand', 'Florasol')}) — {base_url}/produs/{prod['id']}")
        if prod.get('packaging'):
            lines.append(f"- Ambalaje disponibile: {prod.get('packaging')}")
        if prod.get('descriere_scurta'):
            lines.append(f"- Descriere scurtă SEO: {prod.get('descriere_scurta')}")
        full_d = (prod.get('description') or '').replace('\r', '').strip()
        if full_d:
            lines.append(f"- Detalii & instrucțiuni: {full_d}")
        lines.append("")

    lines.append("## 3. Calendarul Grădinarului pe 12 Luni")
    for m_num in range(1, 13):
        m_info = calendar_data.get(str(m_num), {})
        m_name = m_info.get('month_name', f'Luna {m_num}')
        lines.append(f"### Luna {m_num}: {m_name} ({base_url}/calendar/luna/{m_num})")
        if m_info.get('subtitle'):
            lines.append(f"- Subtitlu: {m_info.get('subtitle')}")
        if m_info.get('exterior'):
            lines.append(f"- Exterior & Grădină: {m_info.get('exterior')}")
        if m_info.get('interior'):
            lines.append(f"- Interior & Balcon: {m_info.get('interior')}")
        lines.append("")

    lines.append(f"## 4. Indexul Speciilor Botanice ({len(plants)} Specii)")
    for p in plants:
        p_lat = f" ({p.get('latin_name')})" if p.get('latin_name') else ""
        lines.append(
            f"- [{p.get('name')}{p_lat}]({base_url}/planta/{p.get('id')}): "
            f"Categorie: {p.get('category', 'N/A')} | Origine: {p.get('origin', 'N/A')}"
        )

    return Response("\n".join(lines) + "\n", mimetype="text/plain")

# --- ADMIN PANEL & AUTHENTICATION ---

MIN_ADMIN_PASSWORD_LENGTH = 12

def get_admin_credentials():
    config = load_json('admin_config.json')
    if not isinstance(config, dict) or not config.get('username') or not config.get('password_hash'):
        return None
    return config

def check_admin_credentials(username, password):
    config = get_admin_credentials()
    if not config:
        return False
    if username != config.get('username'):
        return False
    pwd_hash = config.get('password_hash')
    if not pwd_hash or not isinstance(pwd_hash, str):
        return False
    try:
        return check_password_hash(pwd_hash, password)
    except ValueError:
        return False

def update_admin_password(new_password):
    config = get_admin_credentials()
    if not config:
        return False
    config['password_hash'] = generate_password_hash(new_password)
    save_json('admin_config.json', config)
    return True

def setup_admin_cli():
    """One-time interactive CLI setup for creating/updating the admin account."""
    import getpass
    print("=== PlanteOnline.ro — Configurare Cont Administrator ===")
    username = input("Nume utilizator admin: ").strip()
    if not username:
        print("Eroare: Numele de utilizator nu poate fi gol.")
        return False
    password = getpass.getpass(f"Parolă admin (minim {MIN_ADMIN_PASSWORD_LENGTH} caractere): ").strip()
    if len(password) < MIN_ADMIN_PASSWORD_LENGTH:
        print(f"Eroare: Parola trebuie să aibă cel puțin {MIN_ADMIN_PASSWORD_LENGTH} caractere.")
        return False
    confirm = getpass.getpass("Confirmă parola admin: ").strip()
    if password != confirm:
        print("Eroare: Parolele nu coincid.")
        return False
    config = {
        'username': username,
        'password_hash': generate_password_hash(password)
    }
    save_json('admin_config.json', config)
    print(f"Contul de administrator '{username}' a fost salvat cu parolă criptată în data/admin_config.json.")
    return True

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('admin_logged_in'):
            flash('Trebuie să vă autentificați pentru a accesa panoul de administrare.', 'warning')
            return redirect(url_for('admin_login', next=request.url))
        return f(*args, **kwargs)
    return decorated_function

@app.route('/admin/process_import', methods=['POST'])
@admin_required
def admin_process_import():
    import process_import_folder
    report = process_import_folder.run_import()
    flash(report['message'], 'success')
    return redirect(url_for('admin_panel', tab='products'))

MAX_LOGIN_ATTEMPTS = 8
LOGIN_WINDOW_SECONDS = 300  # 5 minutes
LOGIN_ATTEMPTS_FILE = os.path.join(LOG_DIR, 'login_attempts.json')
ADMIN_LOGIN_LOG_FILE = os.path.join(LOG_DIR, 'admin_login.log')

def _load_login_attempts():
    try:
        if os.path.exists(LOGIN_ATTEMPTS_FILE):
            with open(LOGIN_ATTEMPTS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}

def _save_login_attempts(data):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        tmp_path = LOGIN_ATTEMPTS_FILE + '.tmp'
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(tmp_path, LOGIN_ATTEMPTS_FILE)
    except OSError:
        pass

def _log_admin_login_event(status, client_ip, username, user_agent):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        safe_user = (username or '').replace('\r', ' ').replace('\n', ' ')[:64]
        safe_ua = (user_agent or '').replace('\r', ' ').replace('\n', ' ')[:200]
        line = f"{ts} | {status} | ip={client_ip} | user={safe_user} | ua={safe_ua}\n"
        with open(ADMIN_LOGIN_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(line)
    except OSError:
        pass

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if session.get('admin_logged_in'):
        return redirect(url_for('admin_panel'))
    
    if request.method == 'POST':
        client_ip = request.remote_addr or '127.0.0.1'
        user_agent = request.headers.get('User-Agent', '')
        now_ts = time.time()
        all_attempts = _load_login_attempts()
        # Prune stale entries across all IPs
        pruned = {
            ip: [t for t in ts_list if isinstance(t, (int, float)) and now_ts - t < LOGIN_WINDOW_SECONDS]
            for ip, ts_list in all_attempts.items()
        }
        pruned = {ip: ts_list for ip, ts_list in pruned.items() if ts_list}
        attempts = pruned.get(client_ip, [])

        if len(attempts) >= MAX_LOGIN_ATTEMPTS:
            _save_login_attempts(pruned)
            _log_admin_login_event('RATE_LIMITED', client_ip, request.form.get('username', '').strip(), user_agent)
            flash('Prea multe încercări eșuate de autentificare. Vă rugăm să așteptați 5 minute.', 'danger')
            return render_template('admin_login.html'), 429

        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        
        if check_admin_credentials(username, password):
            pruned.pop(client_ip, None)
            _save_login_attempts(pruned)
            _log_admin_login_event('SUCCESS', client_ip, username, user_agent)
            session.permanent = True
            session['admin_logged_in'] = True
            session['admin_user'] = username
            flash(f'Bun venit în panoul de administrare, {username}!', 'success')
            raw_next = request.args.get('next')
            next_url = raw_next if is_safe_redirect_url(raw_next) else url_for('admin_panel')
            return redirect(next_url)
        else:
            attempts.append(now_ts)
            pruned[client_ip] = attempts
            _save_login_attempts(pruned)
            _log_admin_login_event('FAILED', client_ip, username, user_agent)
            flash('Nume de utilizator sau parolă incorectă. Vă rugăm să încercați din nou.', 'danger')
            
    return render_template('admin_login.html')

@app.route('/admin/logout')
def admin_logout():
    session.clear()
    flash('Ați fost deconectat cu succes din panoul de administrare.', 'success')
    return redirect(url_for('home'))

@app.route('/admin/change-password', methods=['POST'])
@admin_required
def admin_change_password():
    current_password = request.form.get('current_password', '').strip()
    new_password = request.form.get('new_password', '').strip()
    confirm_password = request.form.get('confirm_password', '').strip()
    
    config = get_admin_credentials()
    if not config or not check_admin_credentials(config['username'], current_password):
        flash('Parola actuală introdusă este incorectă!', 'danger')
        return redirect(url_for('admin_panel', tab='password'))
        
    if len(new_password) < MIN_ADMIN_PASSWORD_LENGTH:
        flash(f'Noua parolă trebuie să aibă cel puțin {MIN_ADMIN_PASSWORD_LENGTH} caractere!', 'warning')
        return redirect(url_for('admin_panel', tab='password'))
        
    if new_password != confirm_password:
        flash('Noua parolă și confirmarea acesteia nu coincid!', 'danger')
        return redirect(url_for('admin_panel', tab='password'))
        
    update_admin_password(new_password)
    flash('Parola a fost schimbată cu succes! Noua parolă este activă.', 'success')
    return redirect(url_for('admin_panel', tab='password'))

@app.route('/admin')
@admin_required
def admin_panel():
    articles = load_json('articles.json')
    plants = load_json('plants.json')
    products = load_json('products.json')
    about = load_json('about.json')
    calendar = load_json('calendar.json')

    tab = request.args.get('tab', 'overview')
    edit_id = request.args.get('edit_id', type=int) or request.args.get('edit_plant', type=int)
    edit_item = None

    if edit_id:
        if tab == 'articles':
            edit_item = next((a for a in articles if a['id'] == edit_id), None)
        elif tab == 'products':
            edit_item = next((p for p in products if p['id'] == edit_id), None)
        elif tab == 'plants':
            edit_item = next((p for p in plants if p['id'] == edit_id), None)

    # Gather Showcase / Ghid Vizual images
    showcase_files = []
    if os.path.exists(SHOWCASE_DIR):
        for f in os.listdir(SHOWCASE_DIR):
            if allowed_file(f):
                full_path = os.path.join(SHOWCASE_DIR, f)
                try:
                    size_kb = round(os.path.getsize(full_path) / 1024, 1)
                    size_str = f"{size_kb:.1f} KB" if size_kb < 1024 else f"{(size_kb/1024):.2f} MB"
                    mtime_ts = os.path.getmtime(full_path)
                    mtime_str = datetime.datetime.fromtimestamp(mtime_ts).strftime('%d.%m.%Y %H:%M')
                except OSError:
                    size_str = "N/A"
                    mtime_str = "N/A"
                    mtime_ts = 0
                clean_title = f.rsplit('.', 1)[0].replace('_', ' ').replace('-', ' ').title()
                showcase_files.append({
                    'filename': f,
                    'title': clean_title,
                    'image_url': f"/showcase_img/{f}",
                    'size_str': size_str,
                    'mtime_str': mtime_str,
                    'mtime_ts': mtime_ts
                })
        showcase_files.sort(key=lambda x: x['mtime_ts'], reverse=True)

    stats = {
        'total_articles': len(articles),
        'total_plants': len(plants),
        'total_products': len(products),
        'total_showcase': len(showcase_files),
        'total_views': sum(a.get('views', 0) for a in articles)
    }

    # Distinct categories and attributes for admin filter bars
    article_categories = sorted(list(set(a.get('category', 'Diverse') for a in articles if a.get('category'))))
    plant_categories = sorted(list(set(p.get('category', 'Diverse') for p in plants if p.get('category'))))
    plant_letters = sorted(list(set(p.get('letter', 'A') for p in plants if p.get('letter'))))
    product_brands = sorted(list(set(p.get('brand', 'Florasol') for p in products if p.get('brand'))))
    social = load_json('social.json')

    # Analytics data preparation for stats tab
    analytics_raw = get_analytics()
    traffic_data = analytics_raw.get('traffic', {})
    total_v = traffic_data.get('total_visits', 0)
    sources_dict = traffic_data.get('sources', {})

    social_sources = ['facebook', 'instagram', 'tiktok', 'pinterest']
    social_total = sum(sources_dict.get(s, 0) for s in social_sources)
    social_pct = round((social_total / total_v * 100), 1) if total_v > 0 else 0
    google_total = sources_dict.get('google', 0)
    google_pct = round((google_total / total_v * 100), 1) if total_v > 0 else 0

    platform_configs = [
        {'key': 'google', 'name': 'Google Căutare', 'color': 'indigo', 'icon': 'search', 'desc': 'Trafic organic din motorul Google'},
        {'key': 'facebook', 'name': 'Facebook', 'color': 'blue', 'icon': 'facebook', 'desc': 'Postări, share-uri și grupuri Facebook'},
        {'key': 'instagram', 'name': 'Instagram', 'color': 'pink', 'icon': 'instagram', 'desc': 'Link în bio, stories și postări Instagram'},
        {'key': 'tiktok', 'name': 'TikTok', 'color': 'stone', 'icon': 'video', 'desc': 'Videoclipuri și profil oficial TikTok'},
        {'key': 'pinterest', 'name': 'Pinterest', 'color': 'red', 'icon': 'pin', 'desc': 'Pin-uri salvate și panouri de inspirație'},
        {'key': 'direct', 'name': 'Direct / Altele', 'color': 'emerald', 'icon': 'globe', 'desc': 'Accesare directă, marcaje și alte surse'}
    ]

    sources_stats = []
    for p in platform_configs:
        cnt = sources_dict.get(p['key'], 0)
        pct = round((cnt / total_v * 100), 1) if total_v > 0 else 0
        sources_stats.append({
            'key': p['key'],
            'name': p['name'],
            'count': cnt,
            'percent': pct,
            'color': p['color'],
            'icon': p['icon'],
            'desc': p['desc']
        })

    # Prepare Top Searches
    searches_raw = analytics_raw.get('searches', {})
    total_searches = searches_raw.get('total_searches', 0)
    queries_dict = searches_raw.get('queries', {})
    sorted_queries = []
    for q_term, q_meta in queries_dict.items():
        sorted_queries.append({
            'query': q_term,
            'count': q_meta.get('count', 0),
            'last_searched': q_meta.get('last_searched', ''),
            'results_found': q_meta.get('results_found', 0),
            'target': q_meta.get('target', 'plante')
        })
    sorted_queries.sort(key=lambda x: x['count'], reverse=True)

    # Prepare Top Products Interacted
    products_raw = analytics_raw.get('products', {})
    total_prod_views = products_raw.get('total_views', 0)
    total_prod_clicks = products_raw.get('total_clicks', 0)
    prod_items_dict = products_raw.get('items', {})
    sorted_products = []
    for pid_k, p_meta in prod_items_dict.items():
        v = p_meta.get('views', 0)
        c = p_meta.get('clicks', 0)
        total_inter = v + c
        ctr = round((c / v * 100), 1) if v > 0 else 0
        sorted_products.append({
            'id': pid_k,
            'name': p_meta.get('name', f"Produs #{pid_k}"),
            'brand': p_meta.get('brand', 'Florasol'),
            'views': v,
            'clicks': c,
            'total_interactions': total_inter,
            'ctr': ctr,
            'last_interacted': p_meta.get('last_interacted', ''),
            'image_url': p_meta.get('image_url', '')
        })
    sorted_products.sort(key=lambda x: (x['views'], x['clicks']), reverse=True)

    analytics_prepared = {
        'total_visits': total_v,
        'google_total': google_total,
        'google_pct': google_pct,
        'social_total': social_total,
        'social_pct': social_pct,
        'sources_stats': sources_stats,
        'recent_visits': traffic_data.get('recent_visits', []),
        'total_searches': total_searches,
        'top_queries': sorted_queries,
        'recent_searches': searches_raw.get('recent', []),
        'total_prod_views': total_prod_views,
        'total_prod_clicks': total_prod_clicks,
        'total_prod_interactions': total_prod_views + total_prod_clicks,
        'top_products': sorted_products
    }

    return render_template(
        'admin.html',
        active_tab=tab,
        stats=stats,
        articles=articles,
        article_categories=article_categories,
        plants=plants,
        plant_categories=plant_categories,
        plant_letters=plant_letters,
        products=products,
        product_brands=product_brands,
        showcase_list=showcase_files,
        about=about,
        calendar=calendar,
        social=social,
        analytics=analytics_prepared,
        edit_item=edit_item
    )

# --- ADMIN API / ACTION ROUTES ---

@app.route('/admin/article/save', methods=['POST'])
@admin_required
def admin_save_article():
    articles = load_json('articles.json')
    article_id = request.form.get('id', type=int)
    title = request.form.get('title', '').strip()
    category = request.form.get('category', 'Plante de interior').strip()
    summary = request.form.get('summary', '').strip()
    content = request.form.get('content', '').strip()
    image_url = sanitize_external_url(request.form.get('image_url', '').strip())

    # Check for image file upload
    if 'image_file' in request.files:
        file = request.files['image_file']
        if file and file.filename and allowed_file(file.filename, file):
            filename = slugify_upload_filename(file.filename)
            unique_name = f"art_{int(datetime.datetime.now().timestamp())}_{filename}"
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_name))
            image_url = f"/static/uploads/{unique_name}"

    if not title or not content:
        flash('Titlul și conținutul articolului sunt obligatorii!', 'danger')
        return redirect(url_for('admin_panel', tab='articles'))

    now_str = datetime.datetime.now().strftime("%d.%m.%Y")

    if article_id:
        # Edit existing
        for a in articles:
            if a['id'] == article_id:
                a['title'] = title
                a['category'] = category
                a['summary'] = summary if summary else content[:200] + '...'
                a['content'] = content
                if image_url:
                    a['image_url'] = image_url
                flash('Articolul a fost actualizat cu succes!', 'success')
                break
    else:
        # Create new
        new_id = max([a['id'] for a in articles], default=0) + 1
        new_article = {
            'id': new_id,
            'title': title,
            'category': category,
            'date': now_str,
            'views': 1,
            'summary': summary if summary else content[:200] + '...',
            'content': content,
            'image_url': image_url
        }
        articles.insert(0, new_article)
        flash('Articolul nou a fost publicat cu succes!', 'success')

    save_json('articles.json', articles)
    try:
        from knowledge_base import on_article_saved
        saved_art = next((a for a in articles if a['id'] == (article_id if article_id else new_id)), None)
        if saved_art:
            on_article_saved(saved_art)
    except Exception as e:
        print(f"Error syncing knowledge base for article: {e}")

    return redirect(url_for('admin_panel', tab='articles'))

@app.route('/admin/article/delete/<int:article_id>', methods=['POST'])
@admin_required
def admin_delete_article(article_id):
    articles = load_json('articles.json')
    articles = [a for a in articles if a['id'] != article_id]
    save_json('articles.json', articles)
    try:
        from knowledge_base import sync_database_from_json
        sync_database_from_json()
    except Exception as e:
        print(f"Error syncing database after article deletion: {e}")
    flash(f'Articolul #{article_id} a fost șters.', 'info')
    return redirect(url_for('admin_panel', tab='articles'))

@app.route('/admin/product/save', methods=['POST'])
@admin_required
def admin_save_product():
    products = load_json('products.json')
    prod_id = request.form.get('id', type=int)
    name = request.form.get('name', '').strip()
    brand = request.form.get('brand', 'Florasol').strip()
    code = request.form.get('code', '').strip()
    packaging = request.form.get('packaging', '').strip()
    menu_category = request.form.get('menu_category', '').strip()
    subgroup_title = request.form.get('subgroup_title', '').strip()
    descriere_scurta = request.form.get('descriere_scurta', '').strip()
    description = request.form.get('description', '').strip()
    external_url = request.form.get('external_url', '').strip()
    image_url = request.form.get('image_url', '').strip()

    if external_url and not external_url.startswith(('http://', 'https://', '#', '/')):
        external_url = 'https://' + external_url
    external_url = sanitize_external_url(external_url)
    image_url = sanitize_external_url(image_url)

    # Image upload
    if 'image_file' in request.files:
        file = request.files['image_file']
        if file and file.filename and allowed_file(file.filename, file):
            filename = slugify_upload_filename(file.filename)
            unique_name = f"prod_{int(datetime.datetime.now().timestamp())}_{filename}"
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_name))
            image_url = f"/static/uploads/{unique_name}"

    if not name:
        flash('Numele produsului este obligatoriu!', 'danger')
        return redirect(url_for('admin_panel', tab='products'))

    if prod_id:
        for p in products:
            if p['id'] == prod_id:
                p['name'] = name
                p['brand'] = brand
                p['code'] = code
                p.pop('price', None)
                if packaging:
                    p['packaging'] = packaging
                if menu_category:
                    p['menu_category'] = menu_category
                if subgroup_title:
                    p['subgroup_title'] = subgroup_title
                p['descriere_scurta'] = descriere_scurta
                p['description'] = description
                p['external_url'] = external_url if external_url else p.get('external_url', '')
                if image_url:
                    p['image_url'] = image_url
                    if 'images' in p:
                        p['images'].insert(0, image_url)
                flash('Produsul a fost actualizat cu succes (atât în fereastra pop-up, cât și în meniul Produse Recomandate)!', 'success')
                break
    else:
        new_id = max([p['id'] for p in products], default=0) + 1
        new_product = {
            'id': new_id,
            'name': name,
            'brand': brand,
            'code': code if code else f"MR-{new_id:03d}",
            'packaging': packaging if packaging else '1 L',
            'menu_category': menu_category if menu_category else 'solutii-nutritive',
            'subgroup_title': subgroup_title if subgroup_title else '1. Soluții Nutritive Universale',
            'sort_order': 950 + new_id,
            'descriere_scurta': descriere_scurta,
            'description': description,
            'external_url': external_url if external_url else "https://www.montrose.ro",
            'image_url': image_url,
            'images': [image_url] if image_url else []
        }
        products.append(new_product)
        flash('Produsul recomandat a fost adăugat cu succes!', 'success')

    save_json('products.json', products)
    return redirect(url_for('admin_panel', tab='products'))

@app.route('/admin/product/delete/<int:prod_id>', methods=['POST'])
@admin_required
def admin_delete_product(prod_id):
    products = load_json('products.json')
    products = [p for p in products if p['id'] != prod_id]
    save_json('products.json', products)
    flash(f'Produsul #{prod_id} a fost șters.', 'info')
    return redirect(url_for('admin_panel', tab='products'))

@app.route('/admin/showcase/upload', methods=['POST'])
@admin_required
def admin_upload_showcase():
    if 'showcase_files' not in request.files:
        flash('Nu a fost selectat niciun fișier!', 'danger')
        return redirect(url_for('admin_panel', tab='showcase'))
    
    files = request.files.getlist('showcase_files')
    if not files or all(f.filename == '' for f in files):
        flash('Vă rugăm să alegeți cel puțin o imagine de pe calculator!', 'warning')
        return redirect(url_for('admin_panel', tab='showcase'))
    
    uploaded_count = 0
    for file in files:
        if file and file.filename and allowed_file(file.filename, file):
            orig_name = slugify_upload_filename(file.filename)
            if not orig_name:
                ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else 'jpg'
                orig_name = f"ghid_vizual_{int(datetime.datetime.now().timestamp())}.{ext}"
            
            target_path = os.path.join(SHOWCASE_DIR, orig_name)
            if os.path.exists(target_path):
                base, ext = os.path.splitext(orig_name)
                orig_name = f"{base}_{int(datetime.datetime.now().timestamp())}_{random.randint(100, 999)}{ext}"
                target_path = os.path.join(SHOWCASE_DIR, orig_name)
                
            file.save(target_path)
            uploaded_count += 1
            
    if uploaded_count > 0:
        flash(f'Succes! {uploaded_count} imagine(i) au fost adăugate în secțiunea Ghid Vizual.', 'success')
    else:
        flash('Nicio imagine validă nu a putut fi încărcată. Formate acceptate: JPG, PNG, WEBP, GIF.', 'danger')
        
    return redirect(url_for('admin_panel', tab='showcase'))

@app.route('/admin/showcase/delete/<path:filename>', methods=['POST'])
@admin_required
def admin_delete_showcase(filename):
    safe_filename = os.path.basename(filename)
    target_path = os.path.join(SHOWCASE_DIR, safe_filename)
    
    if os.path.exists(target_path) and os.path.isfile(target_path):
        try:
            os.remove(target_path)
            flash(f'Imaginea „{safe_filename}” a fost ștearsă din Ghidul Vizual.', 'success')
        except Exception as e:
            flash(f'Eroare la ștergerea imaginii: {str(e)}', 'danger')
    else:
        flash('Imaginea nu a fost găsită.', 'danger')
        
    return redirect(url_for('admin_panel', tab='showcase'))

@app.route('/api/plant/suggest-products', methods=['GET', 'POST'])
@admin_required
def api_suggest_plant_products():
    products = load_json('products.json')
    if request.method == 'POST':
        data = request.get_json(silent=True) or request.form.to_dict()
    else:
        data = request.args.to_dict()
        
    recs = recommend_products_for_plant(data, products)
    return jsonify({
        'success': True,
        'primary_substrate': recs['primary_substrate'],
        'primary_fertilizer': recs['primary_fertilizer'],
        'alternatives': recs['alternatives'],
        'recommended_product_ids': recs['recommended_product_ids'],
        'recommended_products_list': recs['recommended_products_list']
    })

@app.route('/api/plant/autofill', methods=['GET', 'POST'])
@admin_required
def api_plant_autofill():
    from plant_autofill import autofill_plant_info
    plants = load_json('plants.json')
    products = load_json('products.json')

    if request.method == 'POST':
        data = request.get_json(silent=True) or request.form.to_dict()
    else:
        data = request.args.to_dict()

    name_input = (data.get('name') or '').strip()
    latin_input = (data.get('latin_name') or '').strip()
    raw_id = data.get('id')
    exclude_id = int(raw_id) if (raw_id is not None and str(raw_id).isdigit()) else None

    res = autofill_plant_info(
        name_input=name_input,
        latin_input=latin_input,
        catalog_plants=plants,
        catalog_products=products,
        exclude_id=exclude_id
    )
    if not res.get('success'):
        return jsonify(res), 400

    p_data = res['plant']
    # Also run product recommendation engine so Sol, Fertilizare, and checkboxes are 100% aligned
    recs = recommend_products_for_plant(p_data, products)
    sub_name = recs['primary_substrate']['name'] if recs.get('primary_substrate') else ''
    fert_name = recs['primary_fertilizer']['name'] if recs.get('primary_fertilizer') else ''

    if sub_name and sub_name.lower() not in (p_data.get('sol') or '').lower():
        p_data['sol'] = f"{p_data['sol'].rstrip('.')} – Recomandat: {sub_name}."
    if fert_name and fert_name.lower() not in (p_data.get('fertilizare') or '').lower():
        p_data['fertilizare'] = f"{p_data['fertilizare'].rstrip('.')} – Recomandat: {fert_name}."

    return jsonify({
        'success': True,
        'source': res.get('source', 'Wikipedia + iNaturalist'),
        'already_exists': res.get('already_exists', False),
        'existing_plant': res.get('existing_plant'),
        'plant': p_data,
        'recommended_product_ids': recs['recommended_product_ids'],
        'primary_substrate': recs['primary_substrate'],
        'primary_fertilizer': recs['primary_fertilizer']
    })

def normalize_plant_image_url(raw_url):
    if not raw_url:
        return ''
    url = raw_url.strip()

    # 1. Convert Wikipedia/Wikimedia MediaViewer links: .../wiki/...#/media/Fișier:Example.jpg
    if '#/media/' in url:
        try:
            after_media = url.split('#/media/', 1)[1].split('?')[0].split('&')[0]
            decoded = urllib.parse.unquote(after_media)
            file_name = decoded.split(':', 1)[1] if ':' in decoded else decoded
            file_name = file_name.strip().replace(' ', '_')
            if file_name:
                return f"https://commons.wikimedia.org/wiki/Special:FilePath/{urllib.parse.quote(file_name)}"
        except Exception:
            pass

    # 2. Convert Wikipedia/Wikimedia File page links: .../wiki/Fișier:Example.jpg or .../wiki/File:Example.jpg
    if ('wikipedia.org/wiki/' in url or 'wikimedia.org/wiki/' in url) and 'Special:FilePath' not in url:
        try:
            wiki_part = url.split('/wiki/', 1)[1].split('?')[0].split('#')[0]
            decoded = urllib.parse.unquote(wiki_part)
            m = re.match(r'^(?:Fișier|Fisier|File|Imagine|Image|Fájl|Datei|Fichier|Archivo|Plik):(.+)$', decoded, re.IGNORECASE)
            if m and m.group(1):
                file_name = m.group(1).strip().replace(' ', '_')
                return f"https://commons.wikimedia.org/wiki/Special:FilePath/{urllib.parse.quote(file_name)}"
        except Exception:
            pass

    return sanitize_external_url(url)

@app.route('/admin/plant/save', methods=['POST'])
@admin_required
def admin_save_plant():
    plants = load_json('plants.json')
    products = load_json('products.json')
    prod_map = {p['id']: p for p in products}

    plant_id = request.form.get('id', type=int)
    name = request.form.get('name', '').strip()
    latin_name = request.form.get('latin_name', '').strip()
    category = request.form.get('category', 'Plante de apartament').strip()
    origin = request.form.get('origin', '').strip()
    flowers = request.form.get('flowers', '').strip()
    leaves = request.form.get('leaves', '').strip()
    shape = request.form.get('shape', '').strip()
    lumina = request.form.get('lumina', '').strip()
    temperatura = request.form.get('temperatura', '').strip()
    udare = request.form.get('udare', '').strip()
    sol = request.form.get('sol', '').strip()
    fertilizare = request.form.get('fertilizare', '').strip()
    description = request.form.get('description', '').strip()
    slot_urls = [
        normalize_plant_image_url(request.form.get('image_url', '').strip()),
        normalize_plant_image_url(request.form.get('image_url_2', '').strip()),
        normalize_plant_image_url(request.form.get('image_url_3', '').strip())
    ]
    plants_upload_dir = os.path.join(app.config['UPLOAD_FOLDER'], 'plants')
    os.makedirs(plants_upload_dir, exist_ok=True)
    for idx in range(3):
        f_key = f"image_file_{idx + 1}"
        if f_key in request.files:
            f_obj = request.files[f_key]
            if f_obj and f_obj.filename and allowed_file(f_obj.filename, f_obj):
                safe_name = slugify_upload_filename(f_obj.filename)
                unique_name = f"plant_{int(datetime.datetime.now().timestamp())}_{idx + 1}_{safe_name}"
                f_obj.save(os.path.join(plants_upload_dir, unique_name))
                slot_urls[idx] = f"/static/uploads/plants/{unique_name}"

    collected_images = [u for u in slot_urls if u]

    if not name:
        flash('Denumirea plantei este obligatorie!', 'danger')
        return redirect(url_for('admin_panel', tab='plants'))

    # Prevent duplicate plants in the database when adding or renaming
    from plant_autofill import find_existing_plant_in_catalog
    dup_plant = find_existing_plant_in_catalog(
        name_input=name,
        latin_input=latin_name,
        catalog_plants=plants,
        exclude_id=plant_id
    )
    if dup_plant:
        flash(f'Atenție! Planta / floarea „{dup_plant["name"]}” (#{dup_plant["id"]}) este deja adăugată în baza de date! Am deschis fișa existentă pentru editare.', 'warning')
        return redirect(url_for('admin_panel', tab='plants', edit_plant=dup_plant['id']))

    letter = name[0].upper()
    care_guide = {
        'lumina': lumina or 'Lumină adecvată speciei.',
        'udare': udare or 'Udare moderată menținând solul reavăn.',
        'sol': sol or 'Sol bine drenat și fertil. Se recomandă Amestec turbă Florasol.',
        'temperatura': temperatura or 'Temperatură adaptată speciei.',
        'fertilizare': fertilizare or 'Fertilizare periodică cu Soluții Nutritive Florasol.'
    }
    requirements = lumina if lumina else 'Lumină și îngrijire conform fișei.'

    # Handle recommended products from form or run auto recommendation engine
    rec_ids = request.form.getlist('recommended_product_ids', type=int)
    if rec_ids:
        saved_recs = [{'id': pid, 'name': prod_map[pid]['name']} for pid in rec_ids if pid in prod_map]
    else:
        temp_plant = {
            'name': name, 'latin_name': latin_name, 'category': category,
            'origin': origin, 'flowers': flowers, 'leaves': leaves,
            'shape': shape, 'description': description, 'care_guide': care_guide
        }
        engine_recs = recommend_products_for_plant(temp_plant, products)
        saved_recs = [{'id': pid, 'name': prod_map[pid]['name']} for pid in engine_recs['recommended_product_ids'] if pid in prod_map]

    if plant_id:
        for p in plants:
            if p['id'] == plant_id:
                p['name'] = name
                p['latin_name'] = latin_name
                p['letter'] = letter
                p['category'] = category
                p['origin'] = origin
                p['flowers'] = flowers
                p['leaves'] = leaves
                p['shape'] = shape
                p['description'] = description
                p['care_guide'] = care_guide
                p['requirements'] = requirements
                p['recommended_products'] = saved_recs
                p['images'] = collected_images[:3]
                flash('Planta a fost actualizată conform noului șablon!', 'success')
                break
    else:
        new_id = max([p['id'] for p in plants], default=0) + 1
        new_plant = {
            'id': new_id,
            'slug': name.lower().replace(' ', '-'),
            'name': name,
            'latin_name': latin_name,
            'letter': letter,
            'category': category,
            'origin': origin,
            'flowers': flowers,
            'leaves': leaves,
            'shape': shape,
            'description': description,
            'care_guide': care_guide,
            'requirements': requirements,
            'images': collected_images[:3],
            'recommended_products': saved_recs
        }
        plants.append(new_plant)
        plants.sort(key=lambda x: (x.get('letter', 'A'), x.get('name', '')))
        flash('Planta nouă a fost adăugată conform noului șablon!', 'success')

    save_json('plants.json', plants)
    try:
        from knowledge_base import on_plant_saved
        target_pid = plant_id if plant_id else new_id
        saved_plant = next((p for p in plants if p['id'] == target_pid), None)
        if saved_plant:
            on_plant_saved(saved_plant)
    except Exception as e:
        print(f"Error syncing knowledge base for plant: {e}")

    return redirect(url_for('admin_panel', tab='plants'))

@app.route('/admin/plant/delete/<int:plant_id>', methods=['POST'])
@admin_required
def admin_delete_plant(plant_id):
    plants = load_json('plants.json')
    plants = [p for p in plants if p['id'] != plant_id]
    save_json('plants.json', plants)
    try:
        from knowledge_base import sync_database_from_json
        sync_database_from_json()
    except Exception as e:
        print(f"Error syncing knowledge base after plant delete: {e}")
    flash(f'Specia #{plant_id} a fost ștearsă din catalog.', 'info')
    return redirect(url_for('admin_panel', tab='plants'))

@app.route('/admin/about/save', methods=['POST'])
@admin_required
def admin_save_about():
    about = load_json('about.json')
    about['title'] = request.form.get('title', about.get('title', '')).strip()
    about['subtitle'] = request.form.get('subtitle', about.get('subtitle', '')).strip()
    about['company_name'] = request.form.get('company_name', about.get('company_name', '')).strip()
    about['founded_year'] = request.form.get('founded_year', about.get('founded_year', 2001))
    about['quality_standards'] = request.form.get('quality_standards', about.get('quality_standards', '')).strip()
    about['description'] = request.form.get('description', about.get('description', '')).strip()
    about['mission'] = request.form.get('mission', about.get('mission', '')).strip()
    about['contact_email'] = request.form.get('contact_email', about.get('contact_email', '')).strip()
    about['contact_phone'] = request.form.get('contact_phone', about.get('contact_phone', '')).strip()
    about['address'] = request.form.get('address', about.get('address', '')).strip()

    save_json('about.json', about)
    flash('Secțiunea Despre Noi a fost actualizată cu succes!', 'success')
    return redirect(url_for('admin_panel', tab='about'))

@app.route('/admin/calendar/save', methods=['POST'])
@admin_required
def admin_save_calendar():
    calendar = load_json('calendar.json')
    month = request.form.get('month', type=int)
    title = request.form.get('title', '').strip()
    subtitle = request.form.get('subtitle', '').strip()
    exterior = request.form.get('exterior_advice', '').strip()
    interior = request.form.get('interior_advice', '').strip()
    content = request.form.get('full_content', '').strip()

    if str(month) in calendar:
        calendar[str(month)]['title'] = title
        if ': ' in title:
            parts = title.split(': ', 1)
            calendar[str(month)]['main_title'] = parts[0].strip()
            calendar[str(month)]['topic'] = parts[1].strip()
        elif ':' in title:
            parts = title.split(':', 1)
            calendar[str(month)]['main_title'] = parts[0].strip()
            calendar[str(month)]['topic'] = parts[1].strip()
        else:
            calendar[str(month)]['main_title'] = f"Calendarul Grădinarului - Luna {calendar[str(month)]['month_name']}"
            calendar[str(month)]['topic'] = title
        calendar[str(month)]['subtitle'] = subtitle
        calendar[str(month)]['exterior_advice'] = exterior
        calendar[str(month)]['interior_advice'] = interior
        calendar[str(month)]['full_content'] = content
        save_json('calendar.json', calendar)
        flash(f'Sfaturile pentru luna {calendar[str(month)]["month_name"]} au fost actualizate!', 'success')
    else:
        flash('Lună invalidă.', 'danger')

    return redirect(url_for('admin_panel', tab='calendar'))

@app.route('/admin/social/save', methods=['POST'])
@admin_required
def admin_save_social():
    social = load_json('social.json') or {}
    social['enabled'] = ('enabled' in request.form)
    social['title'] = request.form.get('title', 'Urmărește-ne pe Social Media').strip()
    social['subtitle'] = request.form.get('subtitle', '').strip()
    social['facebook_enabled'] = ('facebook_enabled' in request.form)
    social['facebook_url'] = sanitize_external_url(request.form.get('facebook_url', '').strip())
    social['instagram_enabled'] = ('instagram_enabled' in request.form)
    social['instagram_url'] = sanitize_external_url(request.form.get('instagram_url', '').strip())
    social['tiktok_enabled'] = ('tiktok_enabled' in request.form)
    social['tiktok_url'] = sanitize_external_url(request.form.get('tiktok_url', '').strip())
    social['pinterest_enabled'] = ('pinterest_enabled' in request.form)
    social['pinterest_url'] = sanitize_external_url(request.form.get('pinterest_url', '').strip())
    save_json('social.json', social)
    flash('Setările pentru Social Media au fost actualizate cu succes!', 'success')
    return redirect(url_for('admin_panel', tab='social'))

@app.route('/admin/stats/reset', methods=['POST'])
@admin_required
def admin_reset_stats():
    section = request.form.get('section', 'all')
    data = get_analytics()
    if section in ['traffic', 'all']:
        data['traffic'] = {'total_visits': 0, 'sources': {'google': 0, 'facebook': 0, 'instagram': 0, 'tiktok': 0, 'pinterest': 0, 'direct': 0}, 'recent_visits': []}
    if section in ['searches', 'all']:
        data['searches'] = {'total_searches': 0, 'queries': {}, 'recent': []}
    if section in ['products', 'all']:
        data['products'] = {'total_views': 0, 'total_clicks': 0, 'items': {}}
    save_analytics(data)
    flash('Datele statistice au fost resetate cu succes!', 'success')
    return redirect(url_for('admin_panel', tab='stats'))

@app.route('/api/upload', methods=['POST'])
@admin_required
def api_upload_media():
    if 'file' not in request.files:
        return jsonify({'error': 'Niciun fișier selectat'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'Niciun fișier selectat'}), 400
    if file and allowed_file(file.filename, file):
        filename = slugify_upload_filename(file.filename)
        unique_name = f"upload_{int(datetime.datetime.now().timestamp())}_{filename}"
        file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_name))
        return jsonify({
            'success': True,
            'url': f"/static/uploads/{unique_name}",
            'filename': unique_name
        })
    return jsonify({'error': 'Format de fișier nepermis'}), 400

@app.route('/api/product/<int:prod_id>')
def api_get_product(prod_id):
    products = load_json('products.json')
    p = next((item for item in products if item['id'] == prod_id), None)
    if p:
        record_product_interaction(prod_id, 'view')
        return jsonify(p)
    return jsonify({'error': 'Produsul nu a fost găsit'}), 404

_TRACK_CLICKS_BY_IP = {}  # ip -> [timestamps]
TRACK_MAX_CLICKS_PER_MIN = 30

@app.route('/api/track/product/<int:prod_id>', methods=['POST'])
def api_track_product_click(prod_id):
    ua = (request.headers.get('User-Agent') or '').lower()
    if not ua or any(b in ua for b in ('bot', 'crawler', 'spider', 'slurp', 'curl', 'wget', 'python', 'headless', 'scrapy')):
        return jsonify({'success': True, 'ignored': True})
    client_ip = request.remote_addr or '127.0.0.1'
    now_ts = time.time()
    recent = [t for t in _TRACK_CLICKS_BY_IP.get(client_ip, []) if now_ts - t < 60]
    if len(recent) >= TRACK_MAX_CLICKS_PER_MIN:
        _TRACK_CLICKS_BY_IP[client_ip] = recent
        return jsonify({'success': False, 'error': 'Rate limit exceeded'}), 429
    recent.append(now_ts)
    _TRACK_CLICKS_BY_IP[client_ip] = recent
    record_product_interaction(prod_id, 'click')
    return jsonify({'success': True})

@app.route('/api/plant/<int:plant_id>')
def api_get_plant(plant_id):
    plants = load_json('plants.json')
    p = next((item for item in plants if item['id'] == plant_id), None)
    if p:
        return jsonify(p)
    return jsonify({'error': 'Planta nu a fost găsită'}), 404

if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'setup-admin':
        sys.exit(0 if setup_admin_cli() else 1)
    print("Pornire server PlanteOnline Modern pe http://127.0.0.1:5000")
    is_debug = (not IS_PRODUCTION) and (os.environ.get('FLASK_DEBUG', '0') == '1')
    app.run(host='127.0.0.1', port=5000, debug=is_debug)
