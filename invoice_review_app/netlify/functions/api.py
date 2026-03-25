import os
import sys
from pathlib import Path

# Add the project root to sys.path so we can import 'app' and other modules
PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.append(str(PROJECT_ROOT))

# Import the Flask app from app.py
from app import app
import serverless_wsgi

# The handler function that Netlify/AWS Lambda expects
def handler(event, context):
    return serverless_wsgi.handle_request(app, event, context)
