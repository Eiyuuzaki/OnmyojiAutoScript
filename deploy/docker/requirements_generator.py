import os

from deploy.logger import logger

BASE_FOLDER = os.path.dirname(os.path.abspath(__file__))
logger.info(BASE_FOLDER)


def read_file(file):
    out = {}
    with open(file, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            # 限制分割次数并先处理三等号：合法的 package===version 用
            # split('==') 会产生三段触发 ValueError。=== 的版本存为
            # '=version'，write_file 以 name==version 拼回即可原样还原；
            # 其余约束（>=、~=、URL、环境标记等）整行作 name 透传
            if '===' in line:
                name, version = line.split('===', 1)
                out[name.strip()] = '=' + version.strip()
            elif '==' in line:
                name, version = line.split('==', 1)
                out[name.strip()] = version.strip()
            else:
                out[line] = None

    return out


def write_file(file, data):
    lines = []
    for name, version in data.items():
        if version:
            lines.append(f'{name}=={version}')
        else:
            lines.append(str(name))

    with open(file, 'w', encoding='utf-8', newline='') as f:
        text = '\n'.join(lines)
        text = text.replace('#', '\n#').strip()
        f.write(text)


def docker_requirements_generate(requirements_in='requirements.txt'):
    requirements = read_file(requirements_in)

    logger.info(f'Generate requirements for Docker image')
    lock = {}
    new = {}
    logger.info(requirements)
    for name, version in requirements.items():
        # alas-webapp is for windows only
        if name == 'alas-webapp' or name == 'pywin32':
            continue
        if name == 'opencv-python':
            name = 'opencv-python-headless'
            version = '4.7.0.72'
        if name in lock:
            version = lock[name] if not isinstance(lock[name], dict) else lock[name]['version']
            name = name if not isinstance(lock[name], dict) else lock[name]['name']
        new[name] = version

    write_file(os.path.join(BASE_FOLDER, f'./requirements.txt'), data=new)


if __name__ == '__main__':
    docker_requirements_generate()
