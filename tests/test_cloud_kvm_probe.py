import errno
import unittest
from unittest.mock import patch, call
from scripts.cloud_kvm_probe import probe


class ProbeTests(unittest.TestCase):
    @patch('platform.system', return_value='Windows')
    def test_unsupported(self, system):
        self.assertFalse(probe()['ready'])

    @patch('platform.system', return_value='Linux')
    @patch('os.open', return_value=10)
    @patch('os.close')
    @patch('fcntl.ioctl', side_effect=[12, 11])
    def test_success(self, ioctl, close, opened, system):
        self.assertTrue(probe()['ready'])
        self.assertEqual(close.call_args_list, [call(11), call(10)])

    @patch('platform.system', return_value='Linux')
    @patch('os.open', return_value=10)
    @patch('os.close')
    @patch('fcntl.ioctl', side_effect=[12, OSError(errno.EPERM, 'denied')])
    def test_vm_denied(self, ioctl, close, opened, system):
        self.assertEqual(probe(), {'ready': False, 'stage': 'create_vm', 'errno': errno.EPERM})
        close.assert_called_once_with(10)

    @patch('platform.system', return_value='Linux')
    @patch('os.open', side_effect=FileNotFoundError(errno.ENOENT, 'missing'))
    def test_missing(self, opened, system):
        self.assertEqual(probe()['stage'], 'open_device')
