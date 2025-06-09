from flask import Flask, render_template, request, jsonify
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
app.secret_key = 'your_secret_key_here'

# Global variables
llm = None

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

def get_mysql_connection(host, user, password, database):
    try:
        connection = mysql.connector.connect(
            host=host,
            user=user,
            password=password,
            database=database
        )
        return connection
    except Error as e:
        return None

def get_mongo_connection(host, username=None, password=None, database=None):
    try:
        if username and password:
            connection_string = f"mongodb://{username}:{password}@{host}/{database}"
        else:
            connection_string = f"{host}"
        
        client = MongoClient(connection_string)
        client.admin.command('ping')
        return client
    except Exception as e:
        return None

def execute_mysql_queries(host, user, password, database, queries):
    connection = get_mysql_connection(host, user, password, database)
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

def create_mongo_collections(host, username, password, database, schema):
    client = get_mongo_connection(host, username, password, database)
    if not client:
        return False
    
    try:
        db = client[database]
        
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
    """Generate Mermaid ER diagram code with better error handling"""
    if not schema or schema.get('error'):
        return """erDiagram
    error((Error: Invalid Schema))"""
    
    try:
        diagram = ["erDiagram"]
        items = schema.get('tables', []) if schema.get('schema_type') == 'relational' else schema.get('collections', [])
        
        # 1. Create entities with their attributes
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
        
        # 2. Add relationships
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
                
                # Standardize relationship types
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
                return render_template('index.html', error="Please provide an application description")
                
        elif 'deploy_mysql' in request.form:
            host = request.form.get('mysql_host')
            user = request.form.get('mysql_user')
            password = request.form.get('mysql_password')
            database = request.form.get('mysql_database')
            sql_code = request.form.get('sql_code')
            
            if execute_mysql_queries(host, user, password, database, sql_code):
                return render_template('index.html', success="✅ Tables created successfully in MySQL!")
            else:
                return render_template('index.html', error="Failed to create tables in MySQL")
                
        elif 'deploy_mongodb' in request.form:
            host = request.form.get('mongo_host')
            username = request.form.get('mongo_username')
            password = request.form.get('mongo_password')
            database = request.form.get('mongo_database')
            schema_json = request.form.get('schema_json')
            
            try:
                schema = json.loads(schema_json)
                if create_mongo_collections(host, username, password, database, schema):
                    return render_template('index.html', success="✅ Collections created successfully in MongoDB!")
                else:
                    return render_template('index.html', error="Failed to create collections in MongoDB")
            except json.JSONDecodeError:
                return render_template('index.html', error="Invalid schema format")
                
        elif 'test_mysql' in request.form:
            host = request.form.get('mysql_host')
            user = request.form.get('mysql_user')
            password = request.form.get('mysql_password')
            database = request.form.get('mysql_database')
            
            conn = get_mysql_connection(host, user, password, database)
            if conn:
                conn.close()
                return render_template('index.html', success="✅ MySQL connection successful!")
            else:
                return render_template('index.html', error="MySQL connection failed")
                
        elif 'test_mongodb' in request.form:
            host = request.form.get('mongo_host')
            username = request.form.get('mongo_username')
            password = request.form.get('mongo_password')
            database = request.form.get('mongo_database')
            
            client = get_mongo_connection(host, username, password, database)
            if client:
                client.close()
                return render_template('index.html', success="✅ MongoDB connection successful!")
            else:
                return render_template('index.html', error="MongoDB connection failed")
    
    return render_template('index.html')

if __name__ == '__main__':
    app.run(debug=True)