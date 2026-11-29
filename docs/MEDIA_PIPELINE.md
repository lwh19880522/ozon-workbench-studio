# 媒体生产线与离线验证

| 环节 | 实现 |
| --- | --- |
| 从主流程派发、绑定店铺商品 | [工作台服务](../src/ozon_v2/services/workbench_service.py)、[任务包](../src/ozon_v2/images/task_inbox.py) |
| 宿主执行及提示词组合 | [专用 Skill](../skills/ozon-product-media-generator/SKILL.md)、[提示词契约](../skills/ozon-product-media-generator/references/prompt-contract.md) |
| 白底、商业信息图、八宫格、单槽返修 | [白底提示词](../skills/ozon-product-media-generator/assets/white-subject-prompt.txt)、[共享核心](../skills/ozon-product-media-generator/assets/ozon-commercial-infographic-core-prompt.txt)、[整图提示词](../skills/ozon-product-media-generator/assets/gallery-8-grid-prompt.txt)、[返修提示词](../skills/ozon-product-media-generator/assets/repair-slot-prompt.txt) |
| 领任务、存原图、暂存和续跑 | [任务箱 CLI](../scripts/ozon_image_task_inbox.py)、[任务箱实现](../src/ozon_v2/images/task_inbox.py) |
| 裁切、视觉检验与处理 | [图片工具 CLI](../scripts/ozon_image_worker.py)、[图片处理](../src/ozon_v2/images/worker.py)、[版式与文字](../src/ozon_v2/images/visual_design.py) |
| 单张返修、冻结其他槽位、本地确认 | [图片页与回调](../src/ozon_v2/workbench/local_server.py)、[返修审核](../src/ozon_v2/workbench/image_package_review.py) |
| 视频与封面 | [幻灯片合成](../src/ozon_v2/images/slideshow.py)、[媒体完整性](../src/ozon_v2/images/media_integrity.py) |
| 公网读取、平台提交与回读 | [媒体网关](../src/ozon_v2/adapters/public_media.py)、[Seller API](../src/ozon_v2/adapters/seller_api.py)、[CDN 图片核对](../src/ozon_v2/images/cdn_identity.py) |

在仓库根目录安装开发依赖并运行离线测试。测试使用虚构任务与本地临时图，不需要店铺账号。界面脚本的行为测试还需要可执行的 Node.js。真实模型出图及真实店铺上传，分别需要使用者自己的工具和授权。

```powershell
. .\scripts\local_environment.ps1
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
```

查询参数用 `--help`。任务箱的 `status` 为只读，`claim-next` 会领取任务，`upload-gallery` 会更新店铺。完整操作顺序见[中文手册](USER_GUIDE.md)。
