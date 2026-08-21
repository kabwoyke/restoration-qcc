from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin

# Create the database instance
db = SQLAlchemy()

class User(db.Model, UserMixin):
    __tablename__ = 'users'
    
    # Define SQLite columns
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default='user')
