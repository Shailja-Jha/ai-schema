from flask import Flask, render_template, request, redirect, url_for, session, jsonify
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

app = Flask(__name__)
app.secret_key = 'your_secret_key_here'  # Change this for production

# Initialize Ollama
llm = Ollama(
    model="mistral",
    temperature=0.3,
    num_ctx=2000,
    timeout=120
)

# ==============================================
# OLLAMA SERVER MANAGEMENT
# ==============================================

def is_ollama_installed():
    try:
        subprocess.run(["ollama", "--version"],
                       stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL,
                       check=True)
        return True
    except:
        return False

def start_ollama_server():
    try:
        if os.name == 'nt':
            subprocess.Popen(["ollama", "serve"],
                             creationflags=subprocess.CREATE_NEW_CONSOLE,
                             stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        else:
            subprocess.Popen(["ollama", "serve"],
                             stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE,
                             start_new_session=True)
        return True
    except Exception as e:
        return False

def check_server_ready(timeout=15):
    for i in range(timeout):
        try:
            response = requests.get("http://localhost:11434/api/tags", timeout=2)
            if response.status_code == 200:
                return True
        except requests.exceptions.RequestException:
            time.sleep(1)
    return False

def ensure_ollama_running():
    try:
        response = requests.get("http://localhost:11434/api/tags", timeout=5)
        if response.status_code == 200:
            return True
    except requests.exceptions.RequestException:
        pass

    if not start_ollama_server():
        return False

    return check_server_ready()

# ==============================================
# DATABASE CONNECTION FUNCTIONS
# ==============================================

def get_mysql_connection():
    try:
        connection = mysql.connector.connect(
            host=session.get('mysql_host'),
            user=session.get('mysql_user'),
            password=session.get('mysql_password'),
            database=session.get('mysql_database')
        )
        return connection
    except Error as e:
        return None

def get_mongo_connection():
    try:
        if session.get('mongo_username') and session.get('mongo_password'):
            connection_string = f"mongodb://{session['mongo_username']}:{session['mongo_password']}@{session['mongo_host']}/{session['mongo_database']}"
        else:
            connection_string = f"{session['mongo_host']}"
        
        client = MongoClient(connection_string)
        client.admin.command('ping')
        return client
    except Exception as e:
        return None

def execute_mysql_queries(queries):
    connection = get_mysql_connection()
    if not connection:
        return False
    
    try:
        cursor = connection.cursor()
        for query in queries.split(';'):
            if query.strip():
                cursor.execute(query)
        connection.commit()
        return True
    except Error as e:
        return False
    finally:
        if connection.is_connected():
            cursor.close()
            connection.close()

def create_mongo_collections(schema):
    client = get_mongo_connection()
    if not client:
        return False
    
    try:
        db = client[session.get('mongo_database')]
        
        for collection in schema.get('collections', []):
            db[collection['name']].insert_one({})
            db[collection['name']].delete_many({})
            
            indexes = []
            for field in collection.get('fields', []):
                if 'unique' in field.get('constraints', []):
                    indexes.append((field['name'], pymongo.ASCENDING))
            
            if indexes:
                db[collection['name']].create_index(indexes, unique=True)
        
        return True
    except Exception as e:
        return False
    finally:
        client.close()

# ==============================================
# SCHEMA GENERATION FUNCTIONS
# ==============================================

schema_prompt = PromptTemplate(
    input_variables=["description", "schema_type"],
    template="""
You are a database design expert. Generate a detailed database schema in JSON format ONLY based on:
- Application description: {description}
- Schema type: {schema_type}

Output MUST be a SINGLE VALID JSON object with this EXACT structure:
{{
    "schema_type": "relational|nosql",
    "tables|collections": [
        {{
            "name": "table_name",
            "fields": [
                {{
                    "name": "field_name",
                    "type": "data_type",
                    "constraints": ["constraint1", "constraint2"]
                }}
            ],
            "relationships": [
                {{
                    "type": "1:1|1:N|M:N",
                    "related_to": "related_table",
                    "field": "foreign_key_field"
                }}
            ]
        }}
    ],
    "explanation": "Brief design explanation",
    "sql_code": "Include valid SQL CREATE TABLE statements for all tables, including PRIMARY and FOREIGN KEY constraints if relational. If nosql, leave empty string.",
    "prisma_code": "Include valid Prisma schema code if nosql. If relational, leave empty string."
}}

IMPORTANT RULES:
1. Output ONLY the raw JSON with NO additional text
2. Ensure all quotes are straight double quotes (")
3. No trailing commas in arrays/objects
4. No comments or explanations outside the JSON
5. The "sql_code" must be valid SQL CREATE statements for relational schemas
6. The "prisma_code" must be valid Prisma schema for NoSQL databases
7. Both code fields must come at the end (after explanation)
8. All brackets and braces must be properly closed

BEGIN OUTPUT:
"""
)

def extract_json_from_response(response: str) -> Dict:
    cleaned = response.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    code_blocks = re.findall(r'```(?:json)?\n(.*?)\n```', cleaned, re.DOTALL)
    for block in code_blocks:
        try:
            return json.loads(block.strip())
        except json.JSONDecodeError:
            continue

    start_idx = cleaned.find('{')
    end_idx = cleaned.rfind('}')
    if start_idx != -1 and end_idx != -1:
        potential_json = cleaned[start_idx:end_idx + 1]
        try:
            return json.loads(potential_json)
        except json.JSONDecodeError:
            try:
                fixed = re.sub(r',\s*([}\]])', r'\1', potential_json)
                return json.loads(fixed)
            except json.JSONDecodeError:
                pass

    return {"error": "Failed to extract valid JSON from response", "raw_response": cleaned[:500] + "..."}

def generate_schema(description: str, schema_type: str) -> Dict:
    try:
        chain = schema_prompt | llm
        response = chain.invoke({
            "description": description,
            "schema_type": schema_type
        })
        result = extract_json_from_response(response)
        if "error" in result:
            result["raw_response"] = response[:1000]
        return result
    except Exception as e:
        return {"error": f"Schema generation failed: {str(e)}", "raw_response": str(e)}

def create_mermaid_diagram(schema: Dict) -> str:
    if not schema or schema.get('error'):
        return """erDiagram
    error((Error: Invalid Schema))"""
    
    try:
        diagram = ["erDiagram"]
        items = schema.get('tables', []) if schema.get('schema_type') == 'relational' else schema.get('collections', [])
        
        for item in items:
            if not isinstance(item, dict):
                continue
                
            entity_lines = [f"{item.get('name', 'unnamed')} {{"]
            for field in item.get('fields', []):
                if not isinstance(field, dict):
                    continue
                field_type = str(field.get('type', 'string')).upper()
                field_name = field.get('name', 'unknown')
                entity_lines.append(f"  {field_type} {field_name}")
            entity_lines.append("}")
            diagram.append("\n".join(entity_lines))
        
        for item in items:
            if not isinstance(item, dict):
                continue
                
            for rel in item.get('relationships', []):
                if not isinstance(rel, dict):
                    continue
                    
                src = item.get('name', 'unknown')
                dest = rel.get('related_to', 'unknown')
                rel_type = str(rel.get('type', '1:N')).upper().replace("-", ":")
                rel_field = rel.get('field', '')
                
                if rel_type in ["1:1", "ONE_TO_ONE"]:
                    connector = "||--||"
                elif rel_type in ["1:N", "ONE_TO_MANY"]:
                    connector = "||--o{"
                elif rel_type in ["M:N", "MANY_TO_MANY"]:
                    connector = "}o--o{"
                else:
                    connector = "--"
                
                diagram.append(f'{src} {connector} {dest} : "{rel_field}"')
        
        return "\n".join(diagram)
    
    except Exception as e:
        return f"""erDiagram
    error((Diagram Generation Failed))
    note{{
        {str(e)[:100]}
    }}"""

# ==============================================
# FLASK ROUTES
# ==============================================

@app.route('/', methods=['GET', 'POST'])
def index():
    if not is_ollama_installed():
        return render_template('ollama_setup.html')
    
    if not ensure_ollama_running():
        return render_template('ollama_setup.html')
    
    if request.method == 'POST':
        session['mysql_host'] = request.form.get('mysql_host', 'localhost')
        session['mysql_user'] = request.form.get('mysql_user', 'root')
        session['mysql_password'] = request.form.get('mysql_password', '')
        session['mysql_database'] = request.form.get('mysql_database', 'my_database')
        session['mongo_host'] = request.form.get('mongo_host', '')
        session['mongo_username'] = request.form.get('mongo_username', '')
        session['mongo_password'] = request.form.get('mongo_password', '')
        session['mongo_database'] = request.form.get('mongo_database', 'my_database')
        
        db_type = request.form.get('db_type', 'MySQL')
        
        if 'test_connection' in request.form:
            if db_type == 'MySQL':
                conn = get_mysql_connection()
                if conn:
                    conn.close()
                    return render_template('index.html', success="✅ MySQL connection successful!")
                else:
                    return render_template('index.html', error="❌ MySQL connection failed!")
            else:
                client = get_mongo_connection()
                if client:
                    client.close()
                    return render_template('index.html', success="✅ MongoDB connection successful!")
                else:
                    return render_template('index.html', error="❌ MongoDB connection failed!")
        
        if 'next_page' in request.form:
            return redirect(url_for('schema_design'))
    
    return render_template('index.html')

@app.route('/schema-design', methods=['GET', 'POST'])
def schema_design():
    if request.method == 'POST':
        if 'generate_schema' in request.form:
            description = request.form.get('description', '')
            schema_type = request.form.get('schema_type', 'relational').lower()
            
            if not description:
                return render_template('schema_design.html', error="Please provide an application description")
            
            schema = generate_schema(description, schema_type)
            
            if schema.get('error'):
                return render_template('schema_design.html', 
                                      error=f"{schema['error']}\n\nRaw response preview:\n{schema.get('raw_response', 'None')}")
            
            session['generated_schema'] = schema
            mermaid_code = create_mermaid_diagram(schema)
            
            return render_template('schema_results.html', 
                                 schema=schema,
                                 mermaid_code=mermaid_code)
        
        if 'deploy_mysql' in request.form:
            schema = session.get('generated_schema')
            if schema and schema.get('sql_code'):
                if execute_mysql_queries(schema['sql_code']):
                    return render_template('schema_results.html', 
                                         schema=schema,
                                         mermaid_code=create_mermaid_diagram(schema),
                                         success="✅ Tables created successfully in MySQL!")
                else:
                    return render_template('schema_results.html', 
                                         schema=schema,
                                         mermaid_code=create_mermaid_diagram(schema),
                                         error="Failed to create tables in MySQL")
        
        if 'deploy_mongo' in request.form:
            schema = session.get('generated_schema')
            if schema and schema.get('collections'):
                if create_mongo_collections(schema):
                    return render_template('schema_results.html', 
                                         schema=schema,
                                         mermaid_code=create_mermaid_diagram(schema),
                                         success="✅ Collections created successfully in MongoDB!")
                else:
                    return render_template('schema_results.html', 
                                         schema=schema,
                                         mermaid_code=create_mermaid_diagram(schema),
                                         error="Failed to create collections in MongoDB")
    
    return render_template('schema_design.html')

# ==============================================
# TEMPLATES (would be in separate HTML files)
# ==============================================

# This would normally be in templates/index.html


if __name__ == '__main__':
    app.run(debug=True)