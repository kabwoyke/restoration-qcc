from flask import Blueprint, request, redirect, url_for, flash , render_template
from flask_login import login_user, logout_user, login_required
from werkzeug.security import check_password_hash,generate_password_hash
from models.models import db  
from models.models import User 

auth_bp = Blueprint('auth', __name__)



@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        # Ensure 'username' matches the 'name' attribute in your HTML input field
        username = request.form.get('username') 
        password = request.form.get('password')
        
        user = User.query.filter_by(username=username).first()
        
        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            print("hello")
            return redirect('/reports/dashboard')
        
        flash('Invalid username or password', 'danger')

    return render_template("auth/login.html")



@auth_bp.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        # 1. Check if the username already exists in SQLite
        existing_user = User.query.filter_by(username=username).first()
        if existing_user:
            flash('Username already exists. Please choose a different one.')
            return redirect(url_for('auth.signup'))
        
        # 2. Hash the user's password securely before saving
        hashed_password = generate_password_hash(password)
        
        # 3. Create the new User object
        new_user = User(username=username, password_hash=hashed_password, role='user')
        
        # 4. Save and commit the user record to the SQLite database
        try:
            db.session.add(new_user)
            db.session.commit()
            flash('Account created successfully! Please log in.')
            return redirect(url_for('auth.login'))
        except Exception as e:
            db.session.rollback()
            flash('An error occurred during registration. Please try again.')
            
    return '''
        <form method="post">
            <h2>Sign Up</h2>
            Username: <input type="text" name="username" required><br>
            Password: <input type="password" name="password" required><br>
            <input type="submit" value="Sign Up">
        </form>
    '''

# 2. Add a logout route to clear the session
@auth_bp.route('/logout')
@login_required # Prevents non-logged-in users from hitting this
def logout():
    logout_user() # Destroys the session
    return redirect("/auth/login")
