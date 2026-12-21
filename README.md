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

**方式一：网页登录（最简单，1.3.0 起）**

打开 `http://<HA地址>:8080/`，页面底部「网易云账号」那一栏：

- **扫码登录（推荐）**：点按钮出二维码，用手机网易云 App 扫 → 手机上点确认即可。**不需要密码，也不会遇到验证码。**
- 手机号/邮箱 + 密码：网易云对接口密码登录常触发人机验证（滑块/短信），也就是很多人遇到的「卡在验证码」，失败就用扫码。
- 粘贴 `MUSIC_U`：浏览器登录 music.163.com → F12 → Application → Cookies → 复制 `MUSIC_U` 的值贴进来。

登录成功会显示昵称，登录态保存在容器 `/app/music_u.txt`，重启应用不用再登。
登录成功后之前的点歌缓存会自动清空，再点歌就是登录态取流。

> 说明：这个页面只在局域网内以明文 HTTP 提供，密码只在局域网内传输一次；介意的话可以用下面方式二。

**方式二：应用配置（等仓库同步后可用）**

HA → 设置 → 应用 → 小智音乐点歌服务 → **配置** → 填 `phone` / `password`（或直接填 `music_u` Cookie）→ 保存 → 重启应用。
配置项存在 `/data/options.json`，服务启动时会依次尝试：配置里的 `music_u` → 上次登录保存的 Cookie → 用 `phone`+`password` 现场登录 → 匿名。

**方式三：只给 Cookie**

浏览器登录 [music.163.com](https://music.163.com) → F12 → Application/存储 → Cookies → 复制 `MUSIC_U` 的值，填进应用配置的 `music_u`。

登录后仍有个别歌放不了（版权/独家），该歌曲在网页版也放不了。

**登录态会过期吗？（1.3.0 起自动续）**

`MUSIC_U` 是登录 Cookie，不是永久的：默认「记住登录」大约能撑一年，中途续期还会往后延；但**改密码、手动退出、异地/多端登录被风控踢下线时会立即失效**。

1.3.0 的兜底逻辑，全部自动，不需要你管：

| 时机 | 动作 |
| --- | --- |
| 启动时 | 用 `MUSIC_U` 查一次登录状态，有效继续用 |
| 每 6 小时（后台守护线程） | 再查一次，掉线了先调「刷新令牌」接口续期 |
| 续期也不行 | 用记住的账号密码自动重新登录（勾了「记住账号」或在应用配置里填了 `phone`/`password` 才有） |
| 都不行 | 退回匿名（热门歌回到 30/45 秒试听），并在面板和 `/health` 里显示 `need_relogin=true`，不会静默变哑巴 |

所以建议登录时**勾上「记住账号，Cookie 过期自动重登」**：密码会明文写在容器 `/app/login.json`（权限 600），只在本机容器内，不联网外传。不想存密码就只在应用配置里填 `phone`/`password`（HA 的配置项是加密存在 `/data/options.json`）。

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