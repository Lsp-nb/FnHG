"""Select the version for a GitHub Actions run and write its release notes."""
import os
from pathlib import Path
import re
import subprocess

from build import manifest_fields, manifest_version, target_names

MANIFEST = 'fnos_app/huangguo/manifest'


def should_publish(version, previous, *, before=None):
    if previous is None:
        return True
    # Only the push replacing the misnumbered v0.1.4 release may decrease
    # the version. Later pushes (including a future 0.1.4) use normal ordering.
    if (before == 'd8370c957cee8c0f8b5118ad6d76194a073f0b8d'
            and previous == '0.1.4' and version == '0.1.1'):
        return True
    return tuple(map(int, version.split('.'))) > tuple(map(int, previous.split('.')))


def release_notes(version, changelog, summary):
    sections = re.split(r'(?m)^##[ \t]+', changelog)
    body = ''
    for section in sections[1:]:
        heading, _, text = section.partition('\n')
        if re.match(rf'^v?{re.escape(version)}(?:\s|$)', heading):
            body = text.strip()
            break
    if not body and summary.startswith(version + ' '):
        body = summary[len(version):].strip()
    if not body:
        body = f'飞牛黄果 v{version}'
    packages = target_names(version)
    return f"""{body}

### 按 NAS 的 CPU 选择一个安装包

| NAS 处理器 | 安装包 | 校验文件 |
| --- | --- | --- |
| Intel / AMD（x86_64、AMD64） | `{packages['x86']}` | `{packages['x86']}.sha256` |
| ARM 64 位（ARM64、aarch64） | `{packages['arm']}` | `{packages['arm']}.sha256` |

在飞牛应用中心选择「手动安装」，上传对应的 `.fpk` 文件。校验文件和源码压缩包无需安装。

> [!WARNING]
> 本包使用 `fnpack --nosign` 构建，未经飞牛开发者签名。飞牛将未签名包限定为本地调试用途，并提示不要公开分发。安装前请核对来源和 SHA-256。
"""


def main():
    event = os.environ['GITHUB_EVENT_NAME']
    if os.environ['GITHUB_REF'] != 'refs/heads/main' or event not in ('push', 'workflow_dispatch'):
        raise ValueError('Expected a main branch push or manual run')
    manifest = Path(MANIFEST).read_text('utf8')
    version = manifest_version(manifest)
    if event == 'push':
        before = os.environ['BEFORE']
        if not re.fullmatch('[0-9a-f]{40}', before):
            raise ValueError('Missing or invalid push base')
        if before == '0' * 40:
            print('新建分支，首次发布请手动运行工作流。')
            return
        try:
            old = subprocess.check_output(['git', 'show', f'{before}:{MANIFEST}'],
                                          encoding='utf8', stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError:
            print('无法读取推送前的版本清单，跳过自动发布；如需发布请手动运行工作流。')
            return
        if not should_publish(version, manifest_version(old), before=before):
            print('版本未递增，跳过发布。')
            return
    changelog_path = Path('CHANGELOG.md')
    changelog = changelog_path.read_text('utf8') if changelog_path.is_file() else ''
    notes = release_notes(version, changelog,
                          manifest_fields(manifest).get('changelog', ''))
    dest = Path('dist/release')
    dest.mkdir(parents=True, exist_ok=True)
    (dest / 'notes.md').write_text(notes, encoding='utf8', newline='\n')
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf8') as output:
        print(f'version={version}', file=output)
    print(f'准备发布飞牛黄果 v{version}')


if __name__ == '__main__':
    main()
