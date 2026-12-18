"""Exercise the public probe and the fail-closed deployment gate offline."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SHA = 'a' * 40


class PublicVerificationTest(unittest.TestCase):
    def test_gate_requires_deploy_and_an_explicit_success(self):
        script = ROOT / 'scripts/neema-verification-gate.sh'
        for deploy, probes, expected in [
            ('success', ('true', '', ''), 0),
            ('success', ('false', 'true', ''), 0),
            ('success', ('false', 'false', 'true'), 0),
            ('success', ('false', '', ''), 1),
            ('success', ('', '', ''), 1),
            ('failure', ('true', '', ''), 1),
            ('cancelled', ('true', '', ''), 1),
        ]:
            with self.subTest(deploy=deploy, probes=probes):
                env = {**os.environ, 'DEPLOY_RESULT': deploy, **dict(zip(('FIRST', 'SECOND', 'THIRD'), probes))}
                result = subprocess.run(['bash', str(script)], env=env, capture_output=True)
                self.assertEqual(result.returncode, expected)

    def test_probe_requires_correct_sha_and_reachable_login(self):
        with tempfile.TemporaryDirectory() as temp:
            bin_dir = Path(temp)
            curl = bin_dir / 'curl'
            curl.write_text('''#!/usr/bin/env python3
import json, os, sys
if sys.argv[-1].endswith('/api/health'):
    if os.environ['FAKE_STATUS'] == 'timeout':
        sys.exit(28)
    if os.environ['FAKE_STATUS'] == 'invalid-json':
        print('not json')
    else:
        print(json.dumps({'status': os.environ['FAKE_STATUS'], 'version': os.environ['FAKE_SHA']}))
else:
    print(os.environ['FAKE_LOGIN_CODE'], end='')
    sys.exit(int(os.environ['FAKE_LOGIN_EXIT']))
''')
            curl.chmod(0o755)
            sleep = bin_dir / 'sleep'
            sleep.write_text('#!/bin/sh\nexit 0\n')
            sleep.chmod(0o755)
            for status, sha, code, curl_exit, expected in [
                ('ok', SHA, '200', '0', 0), ('ok', 'b' * 40, '200', '0', 1),
                ('down', SHA, '200', '0', 1), ('ok', SHA, '302', '0', 1),
                ('ok', SHA, '404', '22', 1), ('ok', SHA, '000', '28', 1),
                ('ok', SHA, '200', '28', 1),
                ('timeout', SHA, '200', '0', 1), ('invalid-json', SHA, '200', '0', 1),
            ]:
                with self.subTest(status=status, sha=sha, code=code, curl_exit=curl_exit):
                    env = {**os.environ, 'PATH': str(bin_dir) + ':' + os.environ['PATH'],
                           'FAKE_STATUS': status, 'FAKE_SHA': sha, 'FAKE_LOGIN_CODE': code,
                           'FAKE_LOGIN_EXIT': curl_exit}
                    result = subprocess.run(['bash', str(ROOT / 'scripts/neema-verify-live.sh'), SHA],
                                            env=env, capture_output=True)
                    self.assertEqual(result.returncode, expected, result.stderr.decode())


if __name__ == '__main__':
    unittest.main()
