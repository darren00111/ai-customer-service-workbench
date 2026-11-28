# AI 智能客服 Windows 完整版

[下载 Windows 完整版（v1.13.0-preview）](https://github.com/darren00111/ai-customer-service-workbench/releases/tag/v1.13.0-preview) · [安装后怎么操作](feige-agent/docs/AI-SETUP.md)

同一个桌面工作台管理多家店铺。抖店可连接飞鸽；拼多多和淘宝／天猫保留接入与验收入口，真实收发能力以客户端和对应平台验收结果为准。不要把预览版当作三平台均已正式验收。

1. 完整解压 Windows 安装包，双击「安装到桌面.cmd」。需要 Edge 和 WebView2，不需要安装 Python。
2. 点「连接千问」，北京区通用 API Key 直接粘贴并验证，不用填写接口地址；百炼账号和用量由商家自行管理。
3. 添加抖店，登录并核对店铺，然后点击「开始接待」。没有完整商品资料也能先接话；答不准时补问，售后交人工。先用同一个测试买家连续发两轮，不要只验证第一条。
4. 把 Word、Excel、文字版 PDF 或 TXT 拖进「导入店铺资料」，核对后启用。试聊中确认的常见问答会在适用范围内沿用。

发行包不含本机店铺、密钥、账号或聊天。ZIP 与离线检查已通过；真实店铺连续收发仍需用测试买家验证。以往社区版和演示教程留作历史参考，不再是本仓库默认版本。

## 从源码运行

Windows 下，在项目根目录运行：

    python -m venv feige-agent/.venv
    feige-agent/.venv/Scripts/python.exe -m pip install -r feige-agent/requirements.txt
    feige-agent/.venv/Scripts/python.exe feige-agent/desktop_main.py

构建桌面包时在 feige-agent 目录运行 build_desktop.ps1。源码和安装包的使用条款见仓库 LICENSE。
