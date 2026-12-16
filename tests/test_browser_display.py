import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from aitestlib.discovery import chromium_ports
from aitestlib.unattended import ManagedChrome, open_options


URL = 'https://example.test/orders'


class DisplayTest(unittest.IsolatedAsyncioTestCase):
    def test_display_selection_and_validation(self):
        self.assertEqual(open_options({'url':URL},None),(URL,False))
        current = ManagedChrome(URL,headless=True)
        self.assertEqual(open_options({'url':URL+'/1'},current),(URL+'/1',True))
        self.assertEqual(open_options({'headless':False},current),(URL,False))
        for invalid in [None, 'false', 0, 1, {}]:
            with self.assertRaises(ValueError):
                open_options({'url':URL,'headless':invalid},None)
        with self.assertRaises(ValueError):
            open_options({'headless':True},None)
        with self.assertRaises(ValueError):
            open_options({'url':URL,'profile':'/tmp'},None)

    async def test_default_persistent_or_isolated(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = str(Path(folder,'chrome-profile').resolve())
            hidden = profile+'-headless'
            with patch('aitestlib.unattended.PROFILE',profile), patch('aitestlib.unattended.HOME',folder), \
                    patch('aitestlib.unattended.HEADLESS_PROFILE',hidden), \
                    patch('aitestlib.unattended.chromium_ports',return_value=[]), \
                    patch('aitestlib.browser.find_browser',return_value='chrome'), \
                    patch('aitestlib.browser.launch') as launch, \
                    patch('aitestlib.browser.wait_active_endpoint',return_value='http://127.0.0.1:9230'):
                for headless,persistent in [(False,True),(True,True),(True,False),(False,False)]:
                    chrome = ManagedChrome(URL,headless=headless,persistent=persistent)
                    await chrome.start()
                    cmd = launch.call_args.args[0]
                    self.assertEqual('--headless=new' in cmd,headless)
                    self.assertEqual('--new-window' in cmd,not headless)
                    self.assertEqual('--user-data-dir='+(hidden if headless else profile) in cmd,persistent)
                    self.assertEqual(chrome.display()['profile_kind'],'persistent' if persistent else 'temporary')
                    self.assertEqual(cmd[-1],'about:blank')
                    await chrome.close()
                    if persistent:
                        self.assertTrue(Path(hidden if headless else profile).is_dir())

    async def test_existing_profile_uses_new_tab_only(self):
        chrome = ManagedChrome(URL)
        page = {'id':'ours','webSocketDebuggerUrl':'ws://127.0.0.1:9444/devtools/page/ours'}
        with patch('aitestlib.unattended.chromium_ports',return_value=[9444]), \
                patch('aitestlib.unattended.new_target',return_value=page) as create, \
                patch('aitestlib.unattended.close_tab') as close, patch('aitestlib.browser.launch') as launch:
            await chrome.start()
            self.assertTrue(chrome.display()['reused_browser'])
            create.assert_called_once_with('http://127.0.0.1:9444')
            launch.assert_not_called()
            await chrome.close()
            close.assert_called_once_with('http://127.0.0.1:9444','ours')

    async def test_do_not_terminate_if_other_pages_exist(self):
        chrome = ManagedChrome(URL)
        process = chrome.process = Mock()
        process.poll.return_value = None
        chrome.endpoint,chrome.target_id = 'http://127.0.0.1:9444','mine'
        with patch('aitestlib.unattended.list_targets',return_value=[{'type':'page','id':'other'}]), \
                patch('aitestlib.unattended.close_tab') as close:
            await chrome.close()
            process.terminate.assert_not_called()
            close.assert_called_once_with('http://127.0.0.1:9444','mine')

    @unittest.skipUnless(os.name=='posix','本机进程枚举只支持 macOS/Linux')
    def test_ignore_other_profiles_and_headless(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder,'Test profile')
            profile.mkdir()
            (profile/'DevToolsActivePort').write_text('9231\n')
            cmd = f'/usr/bin/chromium --user-data-dir={profile}'
            output = '\n'.join([cmd+' --remote-debugging-port=0 --new-window about:blank',
                cmd+' --remote-debugging-port=9232 --headless=new',
                cmd+'-other --remote-debugging-port=9233',
                '/usr/bin/chromium --remote-debugging-port=9222'])
            with patch('aitestlib.discovery.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout=output)):
                self.assertEqual(chromium_ports(headed_profile=profile),[9231])
                self.assertEqual(chromium_ports(headless_profile=profile),[9232])
