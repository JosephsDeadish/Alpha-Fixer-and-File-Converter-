from unittest.mock import patch

import pytest

import main
from src.version import APP_DISPLAY_NAME


def test_single_instance_notice_uses_current_brand():
    with patch("PyQt6.QtCore.QLockFile") as lock_class, \
            patch("PyQt6.QtWidgets.QMessageBox") as message_class:
        lock_class.return_value.tryLock.return_value = False
        with pytest.raises(SystemExit) as exc:
            main._acquire_single_instance_lock()

    assert exc.value.code == 0
    lock_class.return_value.tryLock.assert_called_once_with(500)
    assert APP_DISPLAY_NAME in message_class.return_value.setText.call_args.args[0]
    message_class.return_value.exec.assert_called_once_with()


def test_single_instance_lock_is_retained_when_acquired():
    with patch("PyQt6.QtCore.QLockFile") as lock_class:
        lock_class.return_value.tryLock.return_value = True
        assert main._acquire_single_instance_lock() is lock_class.return_value
