import warnings
def pytest_configure(config): config.addinivalue_line("filterwarnings", "error:Duplicate name")
