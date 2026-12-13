import importlib.util, os
_p = os.path.join(os.path.dirname(__file__), "..", "..", "bin", "lab.py")
spec = importlib.util.spec_from_file_location("lab", _p)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
