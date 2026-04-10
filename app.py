import os
import re
import random
import string
from datetime import datetime, timedelta
from functools import wraps

from gevent import monkey
monkey.patch_all()

from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from flask_socketio import SocketIO, emit, join_room, leave_room
from flask_mail import Mail, Message
import pymysql
import bcrypt
import cloudinary
import cloudinary.uploader
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev-secret-key')
app.config['SESSION_TYPE'] = 'filesystem'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)

# Mail Configuration
app.config['MAIL_SERVER'] = os.getenv('MAIL_SERVER', 'smtp.gmail.com')
app.config['MAIL_PORT'] = int(os.getenv('MAIL_PORT', 587))
app.config['MAIL_USE_TLS'] = os.getenv('MAIL_USE_TLS', 'True') == 'True'
app.config['MAIL_USERNAME'] = os.getenv('MAIL_USERNAME')
app.config['MAIL_PASSWORD'] = os.getenv('MAIL_PASSWORD')

mail = Mail(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='gevent')

# Cloudinary Configuration
cloudinary.config(
    cloud_name=os.getenv('CLOUDINARY_CLOUD_NAME'),
    api_key=os.getenv('CLOUDINARY_API_KEY'),
    api_secret=os.getenv('CLOUDINARY_API_SECRET')
)

# Database Configuration
DB_CONFIG = {
    'host': os.getenv('MYSQL_HOST', 'localhost'),
    'user': os.getenv('MYSQL_USER', 'root'),
    'password': os.getenv('MYSQL_PASSWORD', ''),
    'database': os.getenv('MYSQL_DATABASE', 'matorex_db'),
    'cursorclass': pymysql.cursors.DictCursor
}

def get_db():
    return pymysql.connect(**DB_CONFIG)

def cleanup_expired_pending():
    """Delete all expired pending user records."""
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM pending_users WHERE expires_at < NOW()")
            conn.commit()
    finally:
        conn.close()

# Ensure pending_users table exists
def init_db():
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS pending_users (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    email VARCHAR(255) NOT NULL UNIQUE,
                    username VARCHAR(255) NOT NULL UNIQUE,
                    password_hash VARCHAR(255) NOT NULL,
                    code VARCHAR(6) NOT NULL,
                    expires_at DATETIME NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
    finally:
        conn.close()

init_db()  # run on startup

def hash_password(password):
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

def check_password(password, hashed):
    return bcrypt.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))

def generate_verification_code():
    return ''.join(random.choices(string.digits, k=6))

def send_email(to, subject, body):
    try:
        msg = Message(subject, sender=app.config['MAIL_USERNAME'], recipients=[to])
        msg.body = body
        mail.send(msg)
        return True
    except Exception as e:
        print(f"Email error: {e}")
        return False

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated_function

def get_user(user_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, email, username, profile_pic, bio FROM users WHERE id = %s", (user_id,))
            return cursor.fetchone()
    finally:
        conn.close()

def get_conversations(user_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT DISTINCT 
                    u.id, u.username, u.profile_pic,
                    (SELECT content FROM messages 
                     WHERE (from_user_id = %s AND to_user_id = u.id) 
                        OR (from_user_id = u.id AND to_user_id = %s)
                     ORDER BY created_at DESC LIMIT 1) as last_message,
                    (SELECT created_at FROM messages 
                     WHERE (from_user_id = %s AND to_user_id = u.id) 
                        OR (from_user_id = u.id AND to_user_id = %s)
                     ORDER BY created_at DESC LIMIT 1) as last_message_time,
                    (SELECT COUNT(*) FROM messages 
                     WHERE from_user_id = u.id AND to_user_id = %s AND is_read = FALSE) as unread_count
                FROM users u
                WHERE u.id IN (
                    SELECT DISTINCT from_user_id FROM messages WHERE to_user_id = %s
                    UNION
                    SELECT DISTINCT to_user_id FROM messages WHERE from_user_id = %s
                )
                ORDER BY last_message_time DESC
            """, (user_id, user_id, user_id, user_id, user_id, user_id, user_id))
            return cursor.fetchall()
    finally:
        conn.close()

# ---------- Authentication Routes ----------
@app.route('/')
@login_required
def index():
    return render_template('home.html', username=session.get('username'))

@app.route('/login')
def login_page():
    return render_template('login.html')

@app.route('/register')
def register_page():
    return render_template('register.html')

@app.route('/api/signup', methods=['POST'])
def signup():
    data = request.json
    email = data.get('email', '').strip().lower()
    username = data.get('username', '').strip().lower()
    password = data.get('password', '')
    confirm_password = data.get('confirm_password', '')
    
    if not all([email, username, password, confirm_password]):
        return jsonify({'error': 'All fields are required'}), 400
    
    if password != confirm_password:
        return jsonify({'error': 'Passwords do not match'}), 400
    
    if len(password) < 6:
        return jsonify({'error': 'Password must be at least 6 characters'}), 400
    
    # Username validation: only lowercase letters, numbers, underscore, hyphen, 3-20 chars
    if not re.match(r'^[a-z0-9_-]{3,20}$', username):
        return jsonify({'error': 'Username must be 3-20 characters, only lowercase letters, numbers, underscore (_) and hyphen (-)'}), 400
    
    # Remove expired pending records before checking duplicates
    cleanup_expired_pending()
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            # Check if already verified user exists
            cursor.execute("SELECT id FROM users WHERE email = %s", (email,))
            if cursor.fetchone():
                return jsonify({'error': 'Email already registered'}), 400
            
            cursor.execute("SELECT id FROM users WHERE username = %s", (username,))
            if cursor.fetchone():
                return jsonify({'error': 'Username already taken'}), 400
            
            # Check for pending registration with same email or username (non-expired)
            cursor.execute("SELECT id FROM pending_users WHERE email = %s", (email,))
            if cursor.fetchone():
                return jsonify({'error': 'Email already pending verification. Check your email or try again later.'}), 400
            
            cursor.execute("SELECT id FROM pending_users WHERE username = %s", (username,))
            if cursor.fetchone():
                return jsonify({'error': 'Username already pending verification. Check your email or try again later.'}), 400
            
            password_hash = hash_password(password)
            code = generate_verification_code()
            expires_at = datetime.now() + timedelta(minutes=1)  # 1 minute expiry
            
            cursor.execute(
                "INSERT INTO pending_users (email, username, password_hash, code, expires_at) VALUES (%s, %s, %s, %s, %s)",
                (email, username, password_hash, code, expires_at)
            )
            conn.commit()
            
            send_email(email, "MATOREX Email Verification", f"Your verification code is: {code}\nThis code expires in 1 minute.")
            
            session['pending_verification_email'] = email
            return jsonify({'success': True, 'message': 'Verification code sent to your email'})
    finally:
        conn.close()

@app.route('/api/verify', methods=['POST'])
def verify():
    data = request.json
    code = data.get('code', '').strip()
    email = session.get('pending_verification_email')
    
    if not email:
        return jsonify({'error': 'No pending verification'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT * FROM pending_users WHERE email = %s AND code = %s AND expires_at > NOW()",
                (email, code)
            )
            pending = cursor.fetchone()
            
            if not pending:
                return jsonify({'error': 'Invalid or expired verification code'}), 400
            
            # Insert into real users table
            cursor.execute(
                "INSERT INTO users (email, username, password_hash, is_verified) VALUES (%s, %s, %s, TRUE)",
                (pending['email'], pending['username'], pending['password_hash'])
            )
            user_id = cursor.lastrowid
            
            # Delete pending record
            cursor.execute("DELETE FROM pending_users WHERE email = %s", (email,))
            conn.commit()
            
            session.pop('pending_verification_email', None)
            session['user_id'] = user_id
            session['username'] = pending['username']
            
            return jsonify({'success': True, 'redirect': url_for('friends_page')})
    finally:
        conn.close()

@app.route('/api/login', methods=['POST'])
def login():
    data = request.json
    username = data.get('username', '').strip().lower()
    password = data.get('password', '')
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, username, password_hash, is_verified FROM users WHERE username = %s", (username,))
            user = cursor.fetchone()
            
            if not user or not check_password(password, user['password_hash']):
                return jsonify({'error': 'Invalid username or password'}), 400
            
            if not user['is_verified']:
                return jsonify({'error': 'Please verify your email first'}), 400
            
            session['user_id'] = user['id']
            session['username'] = user['username']
            return jsonify({'success': True, 'redirect': url_for('friends_page')})
    finally:
        conn.close()

@app.route('/api/forgot-password', methods=['POST'])
def forgot_password():
    data = request.json
    email = data.get('email', '').strip()
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM users WHERE email = %s", (email,))
            user = cursor.fetchone()
            
            if not user:
                return jsonify({'error': 'Email not found'}), 400
            
            code = generate_verification_code()
            expires_at = datetime.now() + timedelta(minutes=15)
            cursor.execute(
                "INSERT INTO verification_codes (user_id, code, type, expires_at) VALUES (%s, %s, 'password_reset', %s)",
                (user['id'], code, expires_at)
            )
            conn.commit()
            
            send_email(email, "MATOREX Password Reset", f"Your password reset code is: {code}\nThis code expires in 15 minutes.")
            
            session['reset_user_id'] = user['id']
            return jsonify({'success': True, 'message': 'Reset code sent to your email'})
    finally:
        conn.close()

@app.route('/api/verify-reset-code', methods=['POST'])
def verify_reset_code():
    data = request.json
    code = data.get('code', '').strip()
    user_id = session.get('reset_user_id')
    
    if not user_id:
        return jsonify({'error': 'No password reset in progress'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT * FROM verification_codes WHERE user_id = %s AND code = %s AND type = 'password_reset' AND expires_at > NOW()",
                (user_id, code)
            )
            record = cursor.fetchone()
            
            if not record:
                return jsonify({'error': 'Invalid or expired verification code'}), 400
            
            session['reset_verified'] = True
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/api/reset-password', methods=['POST'])
def reset_password():
    data = request.json
    new_password = data.get('new_password', '')
    user_id = session.get('reset_user_id')
    reset_verified = session.get('reset_verified', False)
    
    if not user_id or not reset_verified:
        return jsonify({'error': 'Unauthorized'}), 400
    
    if len(new_password) < 6:
        return jsonify({'error': 'Password must be at least 6 characters'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            password_hash = hash_password(new_password)
            cursor.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, user_id))
            cursor.execute("DELETE FROM verification_codes WHERE user_id = %s AND type = 'password_reset'", (user_id,))
            conn.commit()
            
            session.pop('reset_user_id', None)
            session.pop('reset_verified', None)
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login_page'))

# ---------- Page Routes ----------
@app.route('/friends')
@login_required
def friends_page():
    return render_template('friends.html', username=session.get('username'))

@app.route('/search')
@login_required
def search_page():
    return render_template('search.html', username=session.get('username'))

@app.route('/profile')
@login_required
def profile_page():
    user = get_user(session['user_id'])
    return render_template('profile.html', username=session.get('username'), user=user)

# ---------- Profile API Routes ----------
@app.route('/api/profile', methods=['GET'])
@login_required
def get_profile():
    user = get_user(session['user_id'])
    return jsonify({
        'username': user['username'],
        'email': user['email'],
        'profile_pic': user['profile_pic'],
        'bio': user['bio'] or ''
    })

@app.route('/api/update-bio', methods=['POST'])
@login_required
def update_bio():
    data = request.json
    bio = data.get('bio', '').strip()
    
    if len(bio) > 500:
        return jsonify({'error': 'Bio must be less than 500 characters'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("UPDATE users SET bio = %s WHERE id = %s", (bio, session['user_id']))
            conn.commit()
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/api/upload-profile-pic', methods=['POST'])
@login_required
def upload_profile_pic():
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400
    
    try:
        upload_result = cloudinary.uploader.upload(file, folder="matorex_profiles")
        image_url = upload_result['secure_url']
        
        conn = get_db()
        with conn.cursor() as cursor:
            cursor.execute("UPDATE users SET profile_pic = %s WHERE id = %s", (image_url, session['user_id']))
            conn.commit()
        
        return jsonify({'success': True, 'url': image_url})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/request-change-password', methods=['POST'])
@login_required
def request_change_password():
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT email FROM users WHERE id = %s", (session['user_id'],))
            user = cursor.fetchone()
            email = user['email']
            
            code = generate_verification_code()
            expires_at = datetime.now() + timedelta(minutes=15)
            cursor.execute(
                "INSERT INTO verification_codes (user_id, code, type, expires_at) VALUES (%s, %s, 'profile_change', %s)",
                (session['user_id'], code, expires_at)
            )
            conn.commit()
            
            send_email(email, "MATOREX Password Change", f"Your password change verification code is: {code}\nThis code expires in 15 minutes.")
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/api/verify-change-password', methods=['POST'])
@login_required
def verify_change_password():
    data = request.json
    code = data.get('code', '').strip()
    new_password = data.get('new_password', '')
    
    if len(new_password) < 6:
        return jsonify({'error': 'Password must be at least 6 characters'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT * FROM verification_codes WHERE user_id = %s AND code = %s AND type = 'profile_change' AND expires_at > NOW()",
                (session['user_id'], code)
            )
            record = cursor.fetchone()
            
            if not record:
                return jsonify({'error': 'Invalid or expired verification code'}), 400
            
            password_hash = hash_password(new_password)
            cursor.execute("UPDATE users SET password_hash = %s WHERE id = %s", (password_hash, session['user_id']))
            cursor.execute("DELETE FROM verification_codes WHERE user_id = %s AND type = 'profile_change'", (session['user_id'],))
            conn.commit()
            
            return jsonify({'success': True})
    finally:
        conn.close()
# ---------- Posts (Feed) API ----------
@app.route('/api/posts', methods=['GET'])
@login_required
def get_posts():
    """Get all posts (public feed) ordered by newest first."""
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT p.id, p.user_id, p.image_url, p.caption, p.created_at,
                       u.username, u.profile_pic
                FROM posts p
                JOIN users u ON p.user_id = u.id
                ORDER BY p.created_at DESC
                LIMIT 50
            """)
            posts = cursor.fetchall()
            for post in posts:
                post['created_at'] = post['created_at'].strftime('%Y-%m-%d %H:%M:%S')
            return jsonify(posts)
    finally:
        conn.close()

@app.route('/api/posts', methods=['POST'])
@login_required
def create_post():
    """Create a new post with image and caption."""
    data = request.json
    caption = data.get('caption', '').strip()
    image_url = data.get('image_url', '').strip()
    
    if not image_url:
        return jsonify({'error': 'Image is required'}), 400
    
    if len(caption) > 500:
        return jsonify({'error': 'Caption too long (max 500 chars)'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO posts (user_id, image_url, caption) VALUES (%s, %s, %s)",
                (session['user_id'], image_url, caption)
            )
            conn.commit()
            return jsonify({'success': True, 'post_id': cursor.lastrowid})
    finally:
        conn.close()

@app.route('/api/posts/<int:post_id>', methods=['PUT'])
@login_required
def update_post(post_id):
    """Update caption of user's own post."""
    data = request.json
    new_caption = data.get('caption', '').strip()
    
    if len(new_caption) > 500:
        return jsonify({'error': 'Caption too long (max 500 chars)'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            # Verify ownership
            cursor.execute(
                "SELECT id FROM posts WHERE id = %s AND user_id = %s",
                (post_id, session['user_id'])
            )
            if not cursor.fetchone():
                return jsonify({'error': 'Post not found or unauthorized'}), 404
            
            cursor.execute(
                "UPDATE posts SET caption = %s WHERE id = %s",
                (new_caption, post_id)
            )
            conn.commit()
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/api/posts/<int:post_id>', methods=['DELETE'])
@login_required
def delete_post(post_id):
    """Delete user's own post."""
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "DELETE FROM posts WHERE id = %s AND user_id = %s",
                (post_id, session['user_id'])
            )
            conn.commit()
            if cursor.rowcount == 0:
                return jsonify({'error': 'Post not found or unauthorized'}), 404
            return jsonify({'success': True})
    finally:
        conn.close()

# ---------- User Profile (View other user's posts) ----------
@app.route('/user/<int:user_id>')
@login_required
def user_profile(user_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, username, profile_pic, bio FROM users WHERE id = %s", (user_id,))
            user = cursor.fetchone()
            if not user:
                return "User not found", 404
            
            cursor.execute("""
                SELECT p.id, p.image_url, p.caption, p.created_at
                FROM posts p
                WHERE p.user_id = %s
                ORDER BY p.created_at DESC
            """, (user_id,))
            posts = cursor.fetchall()
            for post in posts:
                post['created_at'] = post['created_at'].strftime('%Y-%m-%d %H:%M:%S')
            
            return render_template('user_profile.html', 
                                 profile_user=user, 
                                 posts=posts,
                                 username=session.get('username'))
    finally:
        conn.close()    
# ---------- Search API ----------
@app.route('/api/search-users', methods=['GET'])
@login_required
def search_users():
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify([])
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id, username, profile_pic, bio FROM users WHERE username LIKE %s AND id != %s LIMIT 20",
                (f'%{query}%', session['user_id'])
            )
            users = cursor.fetchall()
            return jsonify(users)
    finally:
        conn.close()

# ---------- Friend System API ----------
@app.route('/api/friend-request', methods=['POST'])
@login_required
def send_friend_request():
    data = request.json
    to_user_id = data.get('to_user_id')
    
    if not to_user_id:
        return jsonify({'error': 'User ID required'}), 400
    
    if to_user_id == session['user_id']:
        return jsonify({'error': 'Cannot send request to yourself'}), 400
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT id FROM friend_requests 
                WHERE ((from_user_id = %s AND to_user_id = %s) OR (from_user_id = %s AND to_user_id = %s))
                AND status = 'accepted'
            """, (session['user_id'], to_user_id, to_user_id, session['user_id']))
            if cursor.fetchone():
                return jsonify({'error': 'Already friends'}), 400
            
            cursor.execute("""
                SELECT id, status FROM friend_requests 
                WHERE from_user_id = %s AND to_user_id = %s
            """, (session['user_id'], to_user_id))
            existing = cursor.fetchone()
            if existing:
                if existing['status'] == 'pending':
                    return jsonify({'error': 'Friend request already sent'}), 400
                elif existing['status'] == 'declined':
                    cursor.execute("UPDATE friend_requests SET status = 'pending', updated_at = NOW() WHERE id = %s", (existing['id'],))
                    conn.commit()
                    return jsonify({'success': True, 'message': 'Friend request resent'})
            
            cursor.execute("""
                SELECT id FROM friend_requests 
                WHERE from_user_id = %s AND to_user_id = %s AND status = 'pending'
            """, (to_user_id, session['user_id']))
            if cursor.fetchone():
                return jsonify({'error': 'This user already sent you a request. Please accept it first.'}), 400
            
            cursor.execute(
                "INSERT INTO friend_requests (from_user_id, to_user_id, status) VALUES (%s, %s, 'pending')",
                (session['user_id'], to_user_id)
            )
            conn.commit()
            return jsonify({'success': True, 'message': 'Friend request sent'})
    finally:
        conn.close()

@app.route('/api/friend-request/<int:request_id>/accept', methods=['POST'])
@login_required
def accept_friend_request(request_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT id, from_user_id, to_user_id FROM friend_requests 
                WHERE id = %s AND to_user_id = %s AND status = 'pending'
            """, (request_id, session['user_id']))
            req = cursor.fetchone()
            if not req:
                return jsonify({'error': 'Request not found or not pending'}), 400
            
            cursor.execute("UPDATE friend_requests SET status = 'accepted' WHERE id = %s", (request_id,))
            conn.commit()
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/api/friend-request/<int:request_id>/decline', methods=['POST'])
@login_required
def decline_friend_request(request_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT id FROM friend_requests 
                WHERE id = %s AND to_user_id = %s AND status = 'pending'
            """, (request_id, session['user_id']))
            if not cursor.fetchone():
                return jsonify({'error': 'Request not found'}), 400
            
            cursor.execute("UPDATE friend_requests SET status = 'declined' WHERE id = %s", (request_id,))
            conn.commit()
            return jsonify({'success': True})
    finally:
        conn.close()

@app.route('/api/friends', methods=['GET'])
@login_required
def get_friends():
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT u.id, u.username, u.profile_pic, u.bio
                FROM users u
                JOIN friend_requests fr ON (fr.from_user_id = u.id AND fr.to_user_id = %s) OR (fr.to_user_id = u.id AND fr.from_user_id = %s)
                WHERE fr.status = 'accepted' AND u.id != %s
            """, (session['user_id'], session['user_id'], session['user_id']))
            friends = cursor.fetchall()
            return jsonify(friends)
    finally:
        conn.close()

# ---------- REMOVE FRIEND (WITH MESSAGE DELETION) ----------
@app.route('/api/friends/<int:friend_id>/remove', methods=['POST'])
@login_required
def remove_friend(friend_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            # Start transaction
            conn.begin()
            
            # Delete all messages between current user and friend
            cursor.execute("""
                DELETE FROM messages 
                WHERE (from_user_id = %s AND to_user_id = %s)
                   OR (from_user_id = %s AND to_user_id = %s)
            """, (session['user_id'], friend_id, friend_id, session['user_id']))
            
            # Delete the accepted friend relationship
            cursor.execute("""
                DELETE FROM friend_requests 
                WHERE ((from_user_id = %s AND to_user_id = %s) OR (from_user_id = %s AND to_user_id = %s))
                AND status = 'accepted'
            """, (session['user_id'], friend_id, friend_id, session['user_id']))
            
            conn.commit()
            if cursor.rowcount == 0:
                return jsonify({'error': 'Friend not found'}), 404
            return jsonify({'success': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'error': str(e)}), 500
    finally:
        conn.close()

@app.route('/api/friend-requests/pending', methods=['GET'])
@login_required
def get_pending_requests():
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT fr.id, fr.from_user_id, u.username, u.profile_pic, u.bio
                FROM friend_requests fr
                JOIN users u ON fr.from_user_id = u.id
                WHERE fr.to_user_id = %s AND fr.status = 'pending'
            """, (session['user_id'],))
            requests = cursor.fetchall()
            return jsonify(requests)
    finally:
        conn.close()

@app.route('/api/friend-status/<int:user_id>', methods=['GET'])
@login_required
def get_friend_status(user_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT id FROM friend_requests 
                WHERE ((from_user_id = %s AND to_user_id = %s) OR (from_user_id = %s AND to_user_id = %s))
                AND status = 'accepted'
            """, (session['user_id'], user_id, user_id, session['user_id']))
            if cursor.fetchone():
                return jsonify({'status': 'friends'})
            
            cursor.execute("""
                SELECT id FROM friend_requests 
                WHERE from_user_id = %s AND to_user_id = %s AND status = 'pending'
            """, (session['user_id'], user_id))
            if cursor.fetchone():
                return jsonify({'status': 'pending_sent'})
            
            cursor.execute("""
                SELECT id FROM friend_requests 
                WHERE from_user_id = %s AND to_user_id = %s AND status = 'pending'
            """, (user_id, session['user_id']))
            if cursor.fetchone():
                return jsonify({'status': 'pending_received'})
            
            return jsonify({'status': 'none'})
    finally:
        conn.close()

# ---------- Chat API ----------
@app.route('/api/conversations', methods=['GET'])
@login_required
def get_conversations_api():
    conversations = get_conversations(session['user_id'])
    return jsonify(conversations)

@app.route('/api/messages/<int:user_id>', methods=['GET'])
@login_required
def get_messages(user_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT m.*, u.username, u.profile_pic 
                FROM messages m
                JOIN users u ON m.from_user_id = u.id
                WHERE (from_user_id = %s AND to_user_id = %s)
                   OR (from_user_id = %s AND to_user_id = %s)
                ORDER BY created_at ASC
                LIMIT 100
            """, (session['user_id'], user_id, user_id, session['user_id']))
            messages = cursor.fetchall()
            
            # Mark unread messages as read
            cursor.execute("""
                UPDATE messages SET is_read = TRUE 
                WHERE from_user_id = %s AND to_user_id = %s AND is_read = FALSE
            """, (user_id, session['user_id']))
            conn.commit()
            
            for msg in messages:
                msg['created_at'] = msg['created_at'].strftime('%Y-%m-%d %H:%M:%S')
            
            # Notify sender that messages have been seen
            socketio.emit('messages_seen', {'from_user_id': session['user_id'], 'to_user_id': user_id}, room=f'user_{user_id}')
            
            return jsonify(messages)
    finally:
        conn.close()

@app.route('/api/upload-chat-media', methods=['POST'])
@login_required
def upload_chat_media():
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400
    
    try:
        upload_result = cloudinary.uploader.upload(file, folder="matorex_chat_media")
        return jsonify({'success': True, 'url': upload_result['secure_url']})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ---------- Socket.IO Events ----------
online_users = {}

@socketio.on('join')
def handle_join(data=None):
    user_id = session.get('user_id')
    if user_id:
        join_room(f'user_{user_id}')
        online_users[user_id] = request.sid
        emit('user_online', {'user_id': user_id}, broadcast=True, include_self=False)

@socketio.on('disconnect')
def handle_disconnect():
    user_id = session.get('user_id')
    if user_id and user_id in online_users:
        del online_users[user_id]
        emit('user_offline', {'user_id': user_id}, broadcast=True)

@socketio.on('private_message')
def handle_private_message(data):
    sender_id = session.get('user_id')
    receiver_id = data.get('receiver_id')
    content = data.get('content', '').strip()
    media_url = data.get('media_url', '')
    
    if not sender_id or not receiver_id:
        return
    if not content and not media_url:
        return
    
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO messages (from_user_id, to_user_id, content, media_url) VALUES (%s, %s, %s, %s)",
                (sender_id, receiver_id, content, media_url)
            )
            conn.commit()
            message_id = cursor.lastrowid
            
            cursor.execute("""
                SELECT m.*, u.username, u.profile_pic 
                FROM messages m
                JOIN users u ON m.from_user_id = u.id
                WHERE m.id = %s
            """, (message_id,))
            message = cursor.fetchone()
            message['created_at'] = message['created_at'].strftime('%Y-%m-%d %H:%M:%S')
            
            emit('new_message', message, room=f'user_{receiver_id}')
            emit('message_sent', message, room=f'user_{sender_id}')
    finally:
        conn.close()

@socketio.on('typing')
def handle_typing(data):
    receiver_id = data.get('receiver_id')
    is_typing = data.get('is_typing', False)
    sender_id = session.get('user_id')
    
    if sender_id and receiver_id:
        emit('user_typing', {'sender_id': sender_id, 'is_typing': is_typing}, room=f'user_{receiver_id}')

@socketio.on('mark_read')
def handle_mark_read(data):
    sender_id = session.get('user_id')
    other_user_id = data.get('other_user_id')
    if sender_id and other_user_id:
        conn = get_db()
        try:
            with conn.cursor() as cursor:
                cursor.execute("""
                    UPDATE messages SET is_read = TRUE 
                    WHERE from_user_id = %s AND to_user_id = %s AND is_read = FALSE
                """, (other_user_id, sender_id))
                conn.commit()
                emit('messages_read', {'from_user_id': sender_id, 'to_user_id': other_user_id}, room=f'user_{other_user_id}')
        finally:
            conn.close()

# WebRTC Signaling
@socketio.on('call_user')
def handle_call_user(data):
    target_user_id = data.get('target_user_id')
    caller_id = session.get('user_id')
    signal_data = data.get('signal_data')
    
    if target_user_id and caller_id:
        emit('incoming_call', {
            'caller_id': caller_id,
            'caller_username': session.get('username'),
            'signal_data': signal_data,
            'call_type': data.get('call_type', 'video')
        }, room=f'user_{target_user_id}')

@socketio.on('answer_call')
def handle_answer_call(data):
    caller_id = data.get('caller_id')
    signal_data = data.get('signal_data')
    
    if caller_id:
        emit('call_answered', {'signal_data': signal_data}, room=f'user_{caller_id}')

@socketio.on('ice_candidate')
def handle_ice_candidate(data):
    target_user_id = data.get('target_user_id')
    candidate = data.get('candidate')
    
    if target_user_id:
        emit('ice_candidate', {'candidate': candidate}, room=f'user_{target_user_id}')

@socketio.on('end_call')
def handle_end_call(data):
    target_user_id = data.get('target_user_id')
    if target_user_id:
        emit('call_ended', {}, room=f'user_{target_user_id}')

# ---------- Run the App ----------
if __name__ == '__main__':
    socketio.run(app, debug=True, host='0.0.0.0', port=5000)