import os, sys
os.environ.update(AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test", AWS_DEFAULT_REGION="ap-south-1",
                  RAILKIT_BASE_URL="http://provider.invalid", RAILKIT_API_KEY="x")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
