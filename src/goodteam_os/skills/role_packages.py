"""[INPUT]: 随发行包提供的角色绑定、Skill 文件及版本固定规则。
[OUTPUT]: Role 的必读和按需方法，以及不可变发布引用。
[POS]: 由任务开始边界为默认绑定选择基础方法。
[PROTOCOL]: Update this header on change, then check AGENTS.md
"""
import json
from importlib.resources import files
from pathlib import PurePosixPath

from .models import SkillError, SkillSource, resource_path
from .package import PackageFile, package_from_files

ROLE_METHODS_VERSION = 'role-methods.v1'
_BUILTIN = files('goodteam_os.skills').joinpath('builtin')
_DEFAULTS = json.loads(_BUILTIN.joinpath('defaults.json').read_text(encoding='utf-8'))
ROLE_PACKAGES = _DEFAULTS['roles']


def role_method_package(name):
    if name == 'review-core':
        from .review_protocol import review_core_package

        return review_core_package()
    if not any(name in packages for packages in ROLE_PACKAGES.values()):
        raise SkillError('default_method_unavailable', 'No first-party method package is available for this name.')
    root = _BUILTIN.joinpath(name)
    paths = ['SKILL.md', *map(resource_path, _DEFAULTS['resources'].get(name, []))]
    directories = {str(parent) for path in paths for parent in PurePosixPath(path).parents if parent.parts}
    package = package_from_files((PackageFile(path, root.joinpath(path).read_bytes()) for path in paths),
                                 directories=directories)
    return package, SkillSource('builtin', 'builtin:' + name,
                               revision=ROLE_METHODS_VERSION + ':' + package.digest)


def publish_role_methods(store, subjects):
    """Return explicit versioned defaults; does not modify Team or start jobs."""
    result = {}
    for subject in subjects:
        namespace, _, role = subject.partition(':')
        if namespace not in {'role', 'manager'} or role not in ROLE_PACKAGES:
            raise SkillError('default_method_unavailable', 'No reviewed default methods exist for ' + subject + '.')
        items = []
        for name, activation in ROLE_PACKAGES[role].items():
            package, source = role_method_package(name)
            published = store.publish(package, source, command_key=ROLE_METHODS_VERSION + ':' + name + ':' + package.digest)
            items.append({'skill_id': published.installed.skill_id, 'version_id': published.version.version_id,
                          'package_digest': package.digest, 'activation': activation, 'enabled': True})
        result[subject] = items
    return result
