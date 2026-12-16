import os

# Tests never download maps: tests that need a new area give the system a fake map service.
os.environ["AUTO_AREAS"] = "0"
