import importlib.util
import os
import sys
from importlib.machinery import SourceFileLoader

JOBS = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(JOBS, "_lib"))
sys.dont_write_bytecode = True
import nslib  # noqa: E402,F401


def load_job(job, module_name):
    path = os.path.join(JOBS, job, "run")
    loader = SourceFileLoader(module_name, path)
    spec = importlib.util.spec_from_loader(module_name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod
