import sys
import os

# Set application directory and bundled Python 3.11 vendor packages in search path
app_dir = os.path.dirname(os.path.abspath(__file__))
vendor_dir = os.path.join(app_dir, 'vendor')
if os.path.isdir(vendor_dir) and vendor_dir not in sys.path:
    sys.path.insert(0, vendor_dir)
if app_dir not in sys.path:
    sys.path.insert(0, app_dir)

# Import the Flask app object as 'application' (required by LiteSpeed WSGI / Phusion Passenger)
from app import app as application
