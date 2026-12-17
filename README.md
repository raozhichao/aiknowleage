# 企业内部生产资料库

员工在授权范围内查找、预览或下载已发布资料。培训人员可以把资料发布到全员培训区。账号只由管理员创建，没有自助注册，也没有匿名或公开链接。

首版不做：MCP、复制 GitHub 仓库内容、正文 / OCR / 视频转写 / 三维在线预览。

## Komodo 正式实例

Stack 为 `materials-live`，地址为 https://127.0.0.1:18446 。使用独立 PostgreSQL、原件卷、每日快照和本机自签证书。容器首次启动仅创建管理员和空的全员培训区。仅在空库中读取初始密码，首次登录后在账号管理中重置。不要在该环境执行演示初始化。

镜像构建需要在构建目录 wheels 中准备 Linux x86_64 Python 3.13 的 requirements.txt 依赖轮子。使用 `docker build -t shuoyuan-materials:20261217 .`，镜像由本机 Docker 提供，Komodo 使用 compose.yaml 内容部署，关闭自动拉取。更新时使用新版本标签并同步 Stack。仅从受控的私有目录挂载 admin.txt、db.txt、secret.txt、key.pem 和 cert.pem。首次部署为前三项分别生成 32 字节随机十六进制值并配置 TLS 证书。禁止把私有目录或快照纳入 Git。

Windows 侧 defender-worker.py 和 scan 目录位于独立部署目录中。用户登录后启动扫描，未运行时上传会超时拒收。每 24 小时完整备份到该目录下的 backups，恢复方法见下文。更新时保留卷和凭据。面向其他终端开放前配置可信证书、独立备份存储和常驻扫描服务。

## Windows 本地演示部署与恢复

本机地址为 http://127.0.0.1:8002/ 。当前用户的启动文件夹中有 ShuoyuanKB-8002 快捷方式，登录后启动守护进程。进程退出后会重启应用，运行时每 30 秒检查一次 /ready。登录前和注销后没有常驻服务。可在项目目录运行 `.venv\Scripts\python.exe -m app.runtime`，同一实例只启动一次。首次安装快捷方式运行 `.\install-service.ps1`。

本机部署用 data/deployment.json 选择 PostgreSQL 和原件目录。数据库只监听 127.0.0.1 的 55432 端口。data/cluster 是数据库目录，data/postgres 存放服务器程序，data/originals 是活动原件。旧 kb.sqlite 和 files 为切换前副本。保护 data 下的配置、密钥、数据库凭据和备份。不要提交到仓库。新机器初始化本机模式需要先安装 Windows PostgreSQL 二进制到 data/postgres、准备好离线 SQLite 数据、设置 KB_BACKUPS，再运行 `python -m app.localdb`。

管理员在「组织与运行」查看磁盘空间、扫描配置、最近备份以及角色和组授权。个人和组权限取并集，移除个人授权后仍可能从组继承权限。目录由投稿时的路径自动生成，目录继承空间权限。按 KB-条目数字编号检索。新版本可从历史记录发起，沿用原件时也会创建新版本。生效日为北京时间最早允许审批发布的日期，到期需人工确认。已下架版本按作废记录归档。

### 备份与迁移

守护程序首次启动及距上次成功备份至少 24 小时后执行全量备份。默认部署使用 E:\ShuoyuanKB-Backups，KB_BACKUPS 可指定独立备份卷。首次和后续备份均需预留整库容量，快照由管理员按保留策略清理。运行、服务和备份日志分别位于 data/runtime.log、server.log、backup.log。清单含密码哈希，备份目录只允许授权运维人员访问。备份不包含活动会话、数据库登录凭据、应用密钥和服务程序。

在项目目录使用虚拟环境执行，恢复时仅使用可信快照，目标目录必须尚未创建。

```powershell
.\.venv\Scripts\python.exe -m app.ops verify
.\.venv\Scripts\python.exe -m app.ops backup E:\ShuoyuanKB-Backups
# 将下列目录改为实际快照名
$env:KB_SNAPSHOT = 'E:\ShuoyuanKB-Backups\kb-YYYYMMDDTHHMMSS-ffffff'
.\.venv\Scripts\python.exe -m app.ops restore D:\KB-Restore
```

恢复结果为独立的 kb.sqlite 和 files 目录。使用 KB_DATA 指定恢复目录后在隔离环境验收。迁往其他 PostgreSQL 和 NAS 时先暂停写入并做最终快照，配置 KB_TARGET_POSTGRES 为空库连接串，运行 `python -m app.ops migrate \\nas\share\new-library`。然后将 KB_POSTGRES 与 KB_FILES 指向新库和共享目录，校验后切换。后续备份与恢复均使用相同配置。服务账号需要对共享目录具有读写和重命名权限。

### 安全设置

当前本机使用 Windows Defender 逐份扫描。KB_SCANNER 可设为 defender 或接收单个文件路径并以零退出码表示通过的程序。登录失败 5 次后按账号限制 15 分钟，会话最长 8 小时，空闲约 30 分钟失效。向其他主机开放前，部署 HTTPS 反向代理、设置请求体与连接限制、停用或重置演示账号、设置独立的 KB_SECRET、KB_COOKIE_SECURE=1、KB_SCANNER 和 KB_PRODUCTION=1。生产模式检查这些设置及启用账号的演示密码。更换密钥后需重新登录。

## 新建隔离演示环境

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m app.seed
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

浏览器打开 http://127.0.0.1:8000 。服务应只部署在企业内网或 VPN 上；程序本身拒绝未登录访问，但不判断客户端是否处于 VPN。

审计清理（建议每天一次）：

```bash
.venv/bin/python -m app.cleanup
```

## 测试

```bash
.venv/bin/pytest
```

## 演示账号

密码除管理员外都是 `Demo-pass-1`。管理员是 `admin` / `Admin-pass-1`。`qian.ting` 已停用。

| 用户名 | 姓名 | 用途 |
| --- | --- | --- |
| admin | 系统管理员 | 管理账号、空间和审计。默认拥有所有空间的查看、下载、投稿和维护权限 |
| zhang.jia | 张甲 | 冲压项目A 仅查看；焊接项目B 可查看和下载 |
| li.yi | 李乙 | 不是项目成员，只能看全员培训区 |
| wang.dl | 王下载 | 冲压项目A 可查看和下载 |
| zhao.tg | 赵投稿 | 可向项目 A/B 和冲压车间投稿 |
| qian.wh | 钱维护 | 冲压项目A 的维护者，可下载 |
| sun.wh | 孙维护 | 冲压项目A 的另一位维护者 |
| zhou.whb | 周外维 | 只能维护焊接项目B |
| wu.px | 吴培训 | 可向全员培训区投稿 |
| zheng.ps | 郑培审 | 可审批全员培训区 |

可以手动核对的例子：

- 用张甲搜索「压机安全」，可以预览，不能下载。李乙搜索同一标题没有结果。
- 「工艺参数卡（现行）」已发布；「工艺参数卡（待审修订）」待审，张甲仍看到现行版。
- 「试制报告草稿」和「已下架的旧规程」不会出现在张甲的检索里。
- 搜索「仅正文出现的句子XYZ」没有结果；搜索「点检记录」可以找到条目。
- 「夹具三维模型」只有说明，不能在线打开。有下载权的王下载可以下载 STL。
- 「压机控制程序」只有 GitHub 链接和说明。

## 本次实现采用的假设

这些是首版实现选择，不是新的业务承诺。

- 停用账号使已有会话在下一次请求失效。移出空间后，进行中的传输可以结束；成功移除之后的每一次新请求立即按新权限拒绝。
- 默认由他人审批。空间管理员设置可选双人复核或允许管理员在详情页发布自己的稿件。
- 全员培训区：普通在职员工默认可查看已发布内容，下载、投稿和审批需要单独授权。
- 在职管理员默认拥有所有空间的查看、下载、投稿和维护权限，包括审批和下架，并可查询全库和审计。
- 可预览或播放：Markdown、PDF、.docx、按原文件播放的 MP4（不转码）、JPEG、PNG。不支持旧版 .doc。
- 三维模型和其他允许的附件只保存并按下载权提供，不在线渲染。单文件上限 100 MB。预览失败不会因此授予原件。
- 发布后可立即检索。运行环境默认保留 365 天审计，使用 KB_AUDIT_DAYS 调整。清理仅删除早于期限的记录。
- 审计额外记录账号停用、启用、重置密码（不记录密码本身）、空间权限变更和下架。日志含操作者、时间、动作、对象标识和结果，不含文件内容和下载令牌。

历史原件可由管理员及拥有该空间下载权的维护者下载。已下架版本仅供管理员和维护者查看记录和可用的预览。
