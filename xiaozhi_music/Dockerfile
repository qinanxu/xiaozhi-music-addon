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

EXPOSE 8080
CMD ["python3", "-u", "/app/music_server.py", "8080"]