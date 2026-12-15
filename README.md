## 部署到固定网址（推荐，电脑关闭后仍继续监控）

当前开发环境是临时的，电脑关闭后服务会停止。要获得**固定网址**并让定时任务**7×24 小时运行**，请部署到云平台。

### 最简单方案：Render.com（免费即可起步）

1. 把整个 `novanest-bijia` 文件夹打包成 zip（或上传到 GitHub）。
2. 打开 https://render.com 注册账号（可用 Google/GitHub 登录）。
3. 点击 **New +** → **Web Service**。
4. 选择上传方式：
   - 推荐：把项目推到 GitHub 后连接仓库；
   - 或使用 “Public Git repository” 等方式。
5. 配置：
   - **Name**: novanest-bijia
   - **Runtime**: Python 3
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python app.py`
   - **Instance Type**: Free（免费）或 Starter（更稳定）
6. 点击 **Create Web Service**。
7. 等待部署完成，Render 会给你一个固定网址，例如：`https://novanest-bijia.onrender.com`

部署成功后：
- 打开该网址就能使用。
- 定时任务会在服务器上持续运行（每 6 小时更新自己价格，每 4 小时检查竞品价格）。
- 电脑关闭也不影响。

> 注意：免费实例在长时间无访问时可能会休眠，唤醒后定时任务仍会继续。如需完全不休眠，可升级到付费计划。

### 其他简单选择
- **Railway.app**：界面更现代，免费额度足够起步。
- **Fly.io**：命令行稍多，但性能好。

部署遇到问题可以把截图发给我，我帮你排查。
