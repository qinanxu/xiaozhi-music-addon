# 小智音乐点歌服务（Home Assistant 应用）

给 **小智 AI 音箱**（`Maggotxy/xiaozhi-esp32-music` 固件、`movecall-moji-esp32s3` 板型）用的点歌接口服务。
它实现了固件约定的 `/stream_pcm` 协议，音源走网易云音乐匿名接口，**不需要任何 API Key、不需要登录、不花钱**。

- 设备端请求：`GET /stream_pcm?song=夜曲&artist=周杰伦`
- 返回：`{"title":"夜曲","artist":"周杰伦","audio_url":"http://<HA地址>:8080/audio/<id>","lyric_url":"..."}`
- 服务端再把 MP3 流转发给音箱（音箱自己解码播放，HA 只做转发）

## 一、把代码推到一个 Git 仓库（Gitee 推荐，国内快）

1. 在 [gitee.com](https://gitee.com) 建一个**公开**仓库，名字随意，比如 `xiaozhi-music-addon`，**不要**勾选"初始化仓库"。
2. 在本目录执行（把地址换成你自己的）：

```bash
git init
git add .
git commit -m "小智音乐应用 1.1.0"
git branch -M main
git remote add origin https://gitee.com/你的用户名/xiaozhi-music-addon.git
git push -u origin main
```

3. 把下面两个文件里的 `CHANGE_ME` 改成你的实际地址（改完再 push 一次）：

- `repository.yaml` 的 `url` / `maintainer`
- `xiaozhi_music/config.yaml` 的 `url`

## 二、在 Home Assistant 里安装

> ⚠️ 安装前先停掉之前手工 `docker run` 的那个容器，否则 8080 端口会打架：
> 在 SSH / 终端加载项里执行 `docker stop xiaozhi-music && docker rename xiaozhi-music xiaozhi-music-old`

1. **设置 → 应用（加载项）→ 应用商店** → 右上角 **⋮ → 仓库**（Repositories）
2. 粘贴仓库地址：`https://gitee.com/你的用户名/xiaozhi-music-addon` → 添加 → 关闭
3. 刷新应用商店，会出现 **「小智音乐点歌服务」** → 点进去 → **安装**
   - 第一次安装会在本机编译镜像（约 1~3 分钟，走的是 HA 已有的 python 基底，不需要拉 Docker Hub）
   - 如果卡在 "Pulling image"：说明 supervisor 在尝试联网拉基础镜像，多等一会儿或改用已有镜像（见下方"疑难"）
4. 安装完成后点 **启动**，再打开 **"在侧边栏显示"** 或直接访问 `http://<HA地址>:8080/`

## 三、验证

浏览器打开 `http://<HA地址>:8080/` 会看到一个测试面板，输入歌名点"搜歌试听"就能直接放。
命令行验证：

```bash
curl "http://127.0.0.1:8080/health"
curl "http://127.0.0.1:8080/stream_pcm?song=Yesterday&artist=The%20Beatles"
```

设备端验证：对小智说「你好小智」→「播放周杰伦的夜曲」。

## 四、以后怎么升级

改完代码 → `git push` → HA 应用页面点 **重新加载/更新**（或应用商店右上角"检查更新"），版本号在 `config.yaml` 的 `version` 里改。

## 五、疑难

| 现象 | 处理 |
|---|---|
| 安装时卡在拉基础镜像 | 把 `build.yaml` 里的 `build_from` 改成 HA 本机已有的镜像，如 `homeassistant/aarch64-addon-configurator:6.0.0`（默认就是这个），或换成 `alpine:latest` 并在 Dockerfile 里自己装 python |
| 日志报 `ModuleNotFoundError: pyncm` | 确认 `xiaozhi_music/pyncm/` 目录被一起 push 上去了（26 个文件） |
| 8080 被占用启动失败 | 先 `docker stop` 掉旧的手工容器 |
| 点歌选到翻唱 / 不是原唱 | 先确认这首歌在网易云有没有正版：**周杰伦的全部作品已从网易云下架**（"夜曲""晴天"只会搜到翻唱），换歌手即可。其余歌手若仍选错，调 `music_server.py` 里 `score()` 的权重 |
| 放歌放到一半（30 秒 / 45 秒）就卡住 | 网易云对**未登录/未购买**的付费歌只返回试听片段（接口里 `freeTrialInfo` 有值，`fee=1`）。1.1.2 起会自动在搜索结果里换一首能完整播放的版本；想直接放完整版，见下方"播放完整版" |
| 日志里出现 `[warn] audio 传输不完整` | 上游 CDN 中途掐断，客户端重试即可；持续出现说明网络对 music.126.net 不稳定 |

### 播放完整版（登录网易云）

匿名接口对大部分热门歌只给 30/45 秒试听。登录后按账号权益播放（会员/已购买的歌是完整版）。

**方式一：手机扫码登录（推荐，1.4.0 起）**

打开 `http://<HA地址>:8080/`，页面底部「网易云账号」那里点 **「扫码登录网易云」** → 二维码出来 → 手机网易云 App 扫码 → 手机上点「确认登录」。

不需要密码，也不会遇到验证码，这是最省事的一条路。

也可以直接访问 `http://<HA地址>:8080/qr.svg`：它返回一张二维码图片，能贴到 HA 仪表盘的图片卡片里，或者存成手机书签，随时点开就扫。

登录成功会显示昵称，登录态保存在 `/data/music_u.txt`（HA 给的持久目录，重启、升级应用都不丢），再点歌就是登录态取流。

**方式二：应用配置（可选，只填 Cookie）**

HA → 设置 → 应用 → 小智音乐点歌服务 → **配置** → 只有一项 `music_u` → 粘贴 Cookie → 保存 → 重启应用。

为什么配置页没有手机号/密码：网易云对接口的密码登录强制人机验证（滑块/短信），填了也多半过不去，所以 1.4.0 只保留 Cookie 这一项。密码登录还留在网页面板的「备用方式」折叠区里，能过验证码的账号才用得到。

**方式三：手工拿 Cookie**

浏览器登录 [music.163.com](https://music.163.com) → F12 → Application/存储 → Cookies → 复制 `MUSIC_U` 的值，填进应用配置的 `music_u` 或面板的「粘贴 MUSIC_U」。

登录后仍有个别歌放不了（版权/独家），该歌曲在网页版也放不了。

**登录态会过期吗？（自动续，1.3.0 起）**

`MUSIC_U` 是登录 Cookie，不是永久的：默认「记住登录」大约能撑一年，中途续期还会往后延；但**改密码、手动退出、异地/多端登录被风控踢下线时会立即失效**。

自动兜底逻辑，不需要你管：

| 时机 | 动作 |
| --- | --- |
| 启动时 | 用 `MUSIC_U` 查一次登录状态，有效继续用 |
| 每 6 小时（后台守护线程） | 再查一次，掉线了先调「刷新令牌」接口续期 |
| 续期也不行 | 有记住的账号密码就自动重登（面板「备用方式」里勾了「记住账号」才有） |
| 都不行 | 退回匿名（热门歌回到 30/45 秒试听），并在面板和 `/health` 里显示 `need_relogin=true`，不会静默变哑巴 |

真掉线了，重新扫一次码就行，比折腾密码快。

## 六、目录结构

```
.
├── repository.yaml            # 仓库描述（HA 添加仓库时读取）
├── README.md
└── xiaozhi_music/
    ├── config.yaml            # 应用元数据（名称/版本/架构/端口/侧边栏入口）
    ├── build.yaml             # 基础镜像（按架构）
    ├── Dockerfile
    ├── requirements.txt
    ├── music_server.py        # 点歌服务主程序
    ├── pyncm/                 # 内置依赖（PyPI 上没有这个包）
    ├── icon.png
    └── logo.png
```

## 七、许可

代码随意使用。音源来自网易云音乐匿名接口，仅供个人自用，请勿用于商业用途。
