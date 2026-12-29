# TrendRadar 生产部署

[`TrendRadar CI/CD`](../.github/workflows/production.yml) 在面向 `master` 的 PR 和推送上运行测试。`master` 通过后，GitHub Actions 构建并验证 `linux/amd64` 镜像，上传香港 COS，再由 COS 服务端复制到上海。`43.142.79.157` 从上海 COS 下载、校验 SHA256 并导入镜像。公开入口为 `https://radar.mantisn.site`，发布目录为 `/opt/trendradar`。 [腾讯云 COS 跨地域复制文档](https://cloud.tencent.com/document/product/436/14117)

## 首次配置

1. 在 DNSPod 添加 `radar` 的 A 记录，指向 `43.142.79.157`，并确保公网可访问该服务器的 TCP 80 和 443。SSH 需要从 GitHub Actions runner 可达。
2. 确认服务器上的 `ubuntu` 能运行 `sudo -n docker compose version`。创建发布目录和生产环境文件。已有 `app.env` 时保留原文件。

   ```bash
   sudo install -d -o ubuntu -g ubuntu -m 0750 /opt/trendradar
   if ! sudo test -e /opt/trendradar/app.env; then
     sudo install -o ubuntu -g ubuntu -m 0600 /dev/null /opt/trendradar/app.env
   fi
   ```

   按需在 `app.env` 设置 `AI_API_KEY`、`AI_MODEL`、`AI_API_BASE` 和其他运行凭据。服务默认使用同一 Compose 项目内的收件箱地址接收采集结果。
3. 将专用部署公钥安装到服务器 `ubuntu` 的 `authorized_keys`，将对应私钥存入 GitHub `production` 环境的 `DEPLOY_SSH_KEY`。工作流校验服务器已有的 Ed25519 主机公钥。在同一环境设置 `TENCENT_SECRET_ID`、`TENCENT_SECRET_KEY`，并将已有的香港和上海私有桶全名分别设为变量 `COS_HONG_KONG_BUCKET`、`COS_SHANGHAI_BUCKET`。两边只操作 `trendradar/releases/` 前缀下本次执行的私有对象。服务器通过 SSH 标准输入收到带时效的下载链接，导入完成后删除本次中转对象。 [GitHub 部署环境文档](https://docs.github.com/en/actions/concepts/workflows-and-actions/deployment-environments) · [腾讯云 COS Python 上传文档](https://cloud.tencent.com/document/product/436/65820)
4. 将 `nginx-http.conf` 和 `nginx-https.conf` 上传到服务器。在运行 Nginx 的 Ubuntu 主机上依次启用 HTTP 验证、申请证书、启用 HTTPS。以下命令从这两个文件所在目录运行。`htpasswd` 由 `apache2-utils` 提供，命令会提示输入登录密码。

   ```bash
   sudo install -d /var/www/trendradar-acme
   sudo install -m 0644 nginx-http.conf /etc/nginx/sites-available/trendradar-http
   sudo ln -sfn /etc/nginx/sites-available/trendradar-http /etc/nginx/sites-enabled/trendradar-http
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot certonly --webroot -w /var/www/trendradar-acme -d radar.mantisn.site \
     --deploy-hook 'systemctl reload nginx'
   sudo touch /etc/nginx/trendradar.htpasswd
   sudo chown root:www-data /etc/nginx/trendradar.htpasswd
   sudo chmod 0640 /etc/nginx/trendradar.htpasswd
   sudo htpasswd -B /etc/nginx/trendradar.htpasswd radar
   sudo install -m 0644 nginx-https.conf /etc/nginx/sites-available/trendradar-https
   sudo ln -sfn /etc/nginx/sites-available/trendradar-https /etc/nginx/sites-enabled/trendradar-https
   sudo nginx -t && sudo systemctl reload nginx
   ```

   收件箱以只读方式挂载这份密码哈希文件。网页登录使用 `radar` 和设置的密码，登录有效期为 24 小时，重启收件箱后需重新登录。 [Certbot Webroot 文档](https://eff-certbot.readthedocs.io/en/stable/using.html#webroot)
5. 推送到 `master` 或在 Actions 中选中 `master` 手动运行工作流。发布前，工作流检查 HTTPS 入口和公网 webhook。应用健康检查通过后，部署脚本校验并加载站点的 Nginx 配置，再检查公开登录页和渠道接口。应用启动失败时恢复上一版镜像。 [Docker Compose 启动命令](https://docs.docker.com/reference/cli/docker/compose/up/)

## 采集与数据

- 定时采集沿用北京时间，全天每 15 分钟检查到期的 RSS，每天 08:30 和 20:30 执行完整采集并发送汇总邮件。网页上的手动采集与定时任务共用同一份配置和数据。
- `trendradar-radar_config` 和 `trendradar-radar_output` 两个 Docker 卷保存生产配置、渠道、报告和收件箱 SQLite。首次启动从镜像载入默认配置。此后的发布继续使用生产卷中的配置，以保留在界面内编辑的内容。
- 首页的「采集文章」使用 `output/webhook/deliveries.db` 中的文章和来源表。RSS、Agent Browser 和联网搜索按文章链接归并，推送记录关联到文章来源。升级时，已有的结构化推送会自动加入文章库。按日保存的 RSS 和搜索库继续供报告和增量检测使用。
- 收件箱容器的宿主机端口仅映射到 `127.0.0.1:18765`，由已有 Nginx 提供带登录保护的 HTTPS 访问。采集容器在同一网络命名空间通过环回地址提交 Webhook。
