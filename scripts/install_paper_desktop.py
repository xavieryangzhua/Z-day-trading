"""Build/install the native launcher and LaunchAgent. Does not enable trading."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import store
from paper_schedule import LABEL


def agent():
    return dict(Label=LABEL, ProgramArguments=[str(ROOT/'.venv/bin/python'),str(ROOT/'paper_schedule.py'),'serve'],
        WorkingDirectory=str(ROOT), RunAtLoad=True, KeepAlive=True, ThrottleInterval=30,
        ProcessType='Background', EnvironmentVariables={'PYTHONUNBUFFERED':'1','ZDAY_STORAGE':str(store.HOME)},
        StandardOutPath=str(store.HOME/'paper-schedule-launch.log'),
        StandardErrorPath=str(store.HOME/'paper-schedule-launch.log'))


def build():
    build_dir = store.HOME/'macos'
    # Documents may be managed by File Provider, which can re-add Finder metadata
    # during signing. Build the bundle outside that directory.
    bundle = Path(tempfile.mkdtemp(prefix='zday-paper-build-',dir='/private/tmp'))/'Z-Day Paper.app'
    contents = bundle/'Contents'
    (contents/'MacOS').mkdir(parents=True,exist_ok=True)
    (build_dir/'module-cache').mkdir(parents=True,exist_ok=True)
    plist = dict(CFBundleName='Z-Day Paper',CFBundleDisplayName='Z-Day Paper',
        CFBundleIdentifier=LABEL+'.desktop',CFBundleVersion='2',CFBundleShortVersionString='1.1',
        CFBundlePackageType='APPL',CFBundleExecutable='ZDayPaper',LSMinimumSystemVersion='13.0',
        NSHighResolutionCapable=True, ZDayProjectRoot=str(ROOT),NSDocumentsFolderUsageDescription='读取本机Paper配置、代码及交易日志。')
    with (contents/'Info.plist').open('wb') as f:plistlib.dump(plist,f)
    subprocess.run(['/usr/bin/xcrun','swiftc','-O','-module-cache-path',str(build_dir/'module-cache'),
        '-framework','Cocoa',str(ROOT/'macos/PaperDesktop.swift'),'-o',str(contents/'MacOS/ZDayPaper')],check=True)
    # Finder/cloud metadata on a locally generated bundle is not signable.
    for name in ('com.apple.FinderInfo','com.apple.ResourceFork'):
        subprocess.run(['/usr/bin/xattr','-dr',name,str(bundle)],capture_output=True)
    subprocess.run(['/usr/bin/codesign','--force','--sign','-',str(bundle)],check=True)
    return bundle


def install(bundle, app_only=False):
    dest = Path.home()/'Applications/Z-Day Paper.app'
    dest.parent.mkdir(exist_ok=True)
    if dest.exists():shutil.rmtree(dest)
    shutil.copytree(bundle,dest,copy_function=shutil.copyfile)
    (dest/'Contents/MacOS/ZDayPaper').chmod(0o755)
    subprocess.run(['/usr/bin/codesign','--verify','--strict',str(dest)],check=True)
    if app_only:
        print(dest)
        return
    plist = Path.home()/'Library/LaunchAgents'/f'{LABEL}.plist'
    plist.parent.mkdir(parents=True,exist_ok=True)
    domain=f'gui/{os.getuid()}'
    if plist.exists():subprocess.run(['/bin/launchctl','bootout',domain,str(plist)],capture_output=True)
    with plist.open('wb') as f:plistlib.dump(agent(),f)
    plist.chmod(0o644)
    subprocess.run(['/bin/launchctl','bootstrap',domain,str(plist)],check=True)
    print(dest)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--install',action='store_true')
    p.add_argument('--app-only',action='store_true',help='Only replace the app; leave the LaunchAgent and trading state untouched.')
    args=p.parse_args()
    bundle=build()
    if args.install:install(bundle,app_only=args.app_only)
    else:print(bundle)
