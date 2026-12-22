ARG BUILD_FROM
FROM ${BUILD_FROM}

# 国内网络友好：pip 走阿里云镜像
ENV PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
    PIP_TRUSTED_HOST=mirrors.aliyun.com \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# pyncm 不在 PyPI 上，直接内置进源码目录
COPY pyncm /usr/lib/python3.12/site-packages/pyncm
COPY music_server.py /app/music_server.py
# 入口补丁：抬高原唱权重（不改 music_server.py 本体）
COPY entrypoint.py /app/entrypoint.py

EXPOSE 8080

# 基座镜像自带 s6-overlay 的 ENTRYPOINT=/init，会拉起 configurator 而不是我们的程序，
# 这里清空 ENTRYPOINT，直接由 CMD 启动音乐服务
ENTRYPOINT []
CMD ["python3", "-u", "/app/entrypoint.py", "8080"]
