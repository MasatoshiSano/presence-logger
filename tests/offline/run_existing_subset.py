"""Run an explicit unchanged pytest-independent subset with stdlib unittest.

This is not the full pytest suite. Only modules needing no pytest imports and
only test functions taking no arguments or tmp_path are supported. Assertions
and original test bodies are executed unchanged; unsupported signatures fail.
"""

from __future__ import annotations

import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fakes import forbidden, install_import_doubles, load

install_import_doubles()


def suite():
    result = unittest.TestSuite()
    modules = ["test_oracle_jdbc_client", "test_sender", "test_record_sender"]
    for name in modules:
        module = load("unchanged_" + name, "services/bridge/tests/" + name + ".py")
        for key, function in vars(module).items():
            if not key.startswith("test_") or not inspect.isfunction(function):
                continue
            parameters = list(inspect.signature(function).parameters)
            if parameters not in ([], ["tmp_path"]):
                raise ValueError(f"Unsupported unchanged test fixture: {name}.{key}: {parameters}")

            def call(function=function, parameters=parameters):
                with tempfile.TemporaryDirectory(prefix="presence-existing-") as temporary:
                    if parameters:
                        function(Path(temporary))
                    else:
                        function()

            result.addTest(unittest.FunctionTestCase(call, description=name + "." + key))
    return result


if __name__ == "__main__":
    with (
        patch("socket.socket.connect", side_effect=forbidden),
        patch("socket.create_connection", side_effect=forbidden),
        patch("subprocess.run", side_effect=forbidden),
    ):
        outcome = unittest.TextTestRunner(verbosity=2).run(suite())
    raise SystemExit(0 if outcome.wasSuccessful() else 1)
