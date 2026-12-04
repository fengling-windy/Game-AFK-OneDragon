# 安全政策 (Security Policy)

## 支持版本

目前仅对最新的 `main` 分支及最新发布的 Release 版本提供安全修复。

## 漏洞反馈渠道

如果你发现涉及以下方面的安全隐患，请**不要**直接在公开 Issue 中披露细节：

- 管理员提权脚本（`Game-AFK-OneDragon-Admin.bat`、`tools/launch_admin.vbs`、`tools/hidden_run.vbs`）的命令注入或路径劫持风险；
- 本地事件总线 / 远程控制接口或 Webhook 凭据泄露；
- 子项目进程清理、补丁注入或配置同步导致的非预期文件/进程操作。

请通过 GitHub 仓库的 **Security → Report a vulnerability**（Private Vulnerability Reporting）私密提交，我们将在确认后尽快修复并致谢。
