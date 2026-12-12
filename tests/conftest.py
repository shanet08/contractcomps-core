import os, tempfile

# Tests never touch this copy's real settings or usage log.
os.environ["CC_DATA"] = tempfile.mkdtemp(prefix="cc_data_")
