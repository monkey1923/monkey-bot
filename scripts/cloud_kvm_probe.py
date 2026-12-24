"""Opt-in Linux KVM capability probe; creates only a transient empty VM."""
import json
import os
import platform


def probe():
    if platform.system() != 'Linux':
        return {'ready': False, 'stage': 'unsupported_platform'}
    import fcntl
    fd = vm = None
    stage = 'open_device'
    try:
        fd = os.open('/dev/kvm', os.O_RDWR | os.O_CLOEXEC)
        stage = 'api_version'
        version = fcntl.ioctl(fd, 0xAE00, 0)
        if version != 12:
            return {'ready': False, 'stage': stage, 'api_version': version}
        stage = 'create_vm'
        vm = fcntl.ioctl(fd, 0xAE01, 0)
        return {'ready': True, 'stage': 'empty_vm_created', 'api_version': version}
    except OSError as exc:
        return {'ready': False, 'stage': stage, 'errno': exc.errno}
    finally:
        if vm is not None:
            os.close(vm)
        if fd is not None:
            os.close(fd)


if __name__ == '__main__':
    result = probe()
    print(json.dumps(result))
    raise SystemExit(0 if result['ready'] else 1)
