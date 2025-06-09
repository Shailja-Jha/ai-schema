from flask import Flask, render_template, request, jsonify, redirect, url_for, session, flash
from functools import wraps
import os
import json
import re
import subprocess
import time
import requests
from typing import Dict
from langchain_core.prompts import PromptTemplate
from langchain_community.llms import Ollama
import pymysql
import pymongo
from pymongo import MongoClient
import mysql.connector
from mysql.connector import Error
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = 'your_secret_key_here'  # Change this to a random secret key

# Mock user database (in a real app, use a proper database)
users = {
    "admin": generate_password_hash("admin123"),
    "user": generate_password_hash("user123")
}

# Global variables
llm = None

# ==============================================
# AUTHENTICATION DECORATORS
# ==============================================

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'username' not in session:
            flash('Please log in to access this page.', 'warning')
            return redirect(url_for('login', next=request.url))
        return f(*args, **kwargs)
    return decorated_function

# ==============================================
# AUTHENTICATION ROUTES
# ==============================================

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        if username in users and check_password_hash(users[username], password):
            session['username'] = username
            flash('Login successful!', 'success')
            
            next_page = request.args.get('next')
            return redirect(next_page or url_for('index'))
        else:
            flash('Invalid username or password', 'danger')
    
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.pop('username', None)
    flash('You have been logged out.', 'info')
    return redirect(url_for('login'))

# ==============================================
# MAIN APPLICATION ROUTES (PROTECTED)
# ==============================================

@app.route('/')
@login_required
def index():
    global llm
    
    if not is_ollama_installed():
        return render_template('installation.html')
    
    if not ensure_ollama_running():
        return render_template('installation.html')
    
    # Initialize LLM
    llm = Ollama(
        model="mistral",
        temperature=0.3,
        num_ctx=2000,
        timeout=120
    )
    
    if request.method == 'POST':
        if 'generate_schema' in request.form:
            description = request.form.get('description')
            schema_type = request.form.get('schema_type', 'relational').lower()
            
            if description:
                schema = generate_schema(description, schema_type)
                mermaid_code = create_mermaid_diagram(schema)
                
                return render_template('index.html', 
                                     schema=schema,
                                     mermaid_code=mermaid_code,
                                     description=description,
                                     schema_type=schema_type.capitalize())
            else:
                flash('Please provide an application description', 'danger')
                return render_template('index.html')
                
        elif 'deploy_mysql' in request.form:
            host = request.form.get('mysql_host')
            user = request.form.get('mysql_user')
            password = request.form.get('mysql_password')
            database = request.form.get('mysql_database')
            sql_code = request.form.get('sql_code')
            
            if execute_mysql_queries(host, user, password, database, sql_code):
                flash('✅ Tables created successfully in MySQL!', 'success')
            else:
                flash('Failed to create tables in MySQL', 'danger')
            return render_template('index.html')
                
        elif 'deploy_mongodb' in request.form:
            host = request.form.get('mongo_host')
            username = request.form.get('mongo_username')
            password = request.form.get('mongo_password')
            database = request.form.get('mongo_database')
            schema_json = request.form.get('schema_json')
            
            try:
                schema = json.loads(schema_json)
                if create_mongo_collections(host, username, password, database, schema):
                    flash('✅ Collections created successfully in MongoDB!', 'success')
                else:
                    flash('Failed to create collections in MongoDB', 'danger')
            except json.JSONDecodeError:
                flash('Invalid schema format', 'danger')
            return render_template('index.html')
                
        elif 'test_mysql' in request.form:
            host = request.form.get('mysql_host')
            user = request.form.get('mysql_user')
            password = request.form.get('mysql_password')
            database = request.form.get('mysql_database')
            
            conn = get_mysql_connection(host, user, password, database)
            if conn:
                conn.close()
                flash('✅ MySQL connection successful!', 'success')
            else:
                flash('MySQL connection failed', 'danger')
            return render_template('index.html')
                
        elif 'test_mongodb' in request.form:
            host = request.form.get('mongo_host')
            username = request.form.get('mongo_username')
            password = request.form.get('mongo_password')
            database = request.form.get('mongo_database')
            
            client = get_mongo_connection(host, username, password, database)
            if client:
                client.close()
                flash('✅ MongoDB connection successful!', 'success')
            else:
                flash('MongoDB connection failed', 'danger')
            return render_template('index.html')
    
    return render_template('index.html')

# ==============================================
# HELPER FUNCTIONS (Same as before)
# ==============================================

# [Include all the helper functions from the previous version:
# is_ollama_installed, start_ollama_server, check_server_ready, 
# ensure_ollama_running, get_mysql_connection, get_mongo_connection,
# execute_mysql_queries, create_mongo_collections, schema_prompt,
# extract_json_from_response, generate_schema, create_mermaid_diagram]

if __name__ == '__main__':
    app.run(debug=True)