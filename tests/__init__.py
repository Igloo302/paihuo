import os


def load_tests(loader, _tests, pattern):
    """`python3 -m unittest discover -t . -s tests` runs the classes side by side."""
    from tests import side_by_side

    here = os.path.dirname(os.path.abspath(__file__))
    found = loader.discover(here, pattern or "test*.py", os.path.dirname(here))
    return side_by_side.Suite(found)
