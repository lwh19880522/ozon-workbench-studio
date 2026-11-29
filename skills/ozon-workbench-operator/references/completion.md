# 上传成功与批次对账

## 每款分阶段计数

|状态|最低可核验证据|不能声称|
|资料就绪|锁定SKU、字段、包装定价通过|已经上传|
|提交受理|Seller task_id和请求记录|建品成功|
|建品成功|匹配offer_id/product_id的导入成功及平台商品回读|生图或媒体已完成|
|本地媒体就绪|8张已验收图、视频封面及hash、实际生成日志|Ozon已收到媒体|
|媒体提交受理|图片提交及视频导入结果|转存或审核完成|
|媒体已回读|精确商品新图库8张、视频及封面字段、无阻断导入错误|买家端已验证播放|
|平台审核通过|最新moderate_status与validation_status|已有库存、可购买|

媒体图库检查需记录上传前后：旧的8张图不能冒充新图成功。在线核对图片转为Ozon CDN，并对照精确商品；不能只数URL。视频值可能位于`attributes`或`complex_attributes`，可能由原上传URL变为共享Ozon转码MP4。必须关联同商品同导入任务的新资产；任意一个Ozon视频URL不能证明是本次作品。保留校验范围，不声称验证了未执行的播放或内容逐帧等价。

平台属性回读与用户要求不同（如23536标记代码）时同时记录请求值、用户来源、回读值和警告。非阻断warning可以与建品成功并存，但应明确是否有字段被平台丢弃；词典搜索返回某值不保证导入一定接受它。

## 受支持的媒体命令

从项目根加载`local_environment.ps1`后使用项目python和`--runtime-root`，完整参数以当前CLI `--help`为准：

```text
scripts/ozon_image_task_inbox.py --runtime-root <runtime> status
scripts/ozon_image_task_inbox.py --runtime-root <runtime> media-start
scripts/ozon_image_task_inbox.py --runtime-root <runtime> claim-next
scripts/ozon_image_task_inbox.py --runtime-root <runtime> stage-grid --package <id> --grid <path> --white-anchor <path>
scripts/ozon_image_task_inbox.py --runtime-root <runtime> stage-media --package <id> --image <slot=path> ... --video <path> --video-cover <path>
scripts/ozon_image_task_inbox.py --runtime-root <runtime> upload-gallery --package <id>
scripts/ozon_image_task_inbox.py --runtime-root <runtime> media-stop
```

`awaiting_media_confirmation`是待核验；进程exit0并不代表上传完成。再次对同package执行upload-gallery会复用已保存提交并读取状态；先排除仍在运行的同包进程，不并发重试。

`awaiting_product`保留本地媒体，待精确product_id绑定后再上传。`claim-next=idle`可能是其他包在运行、等待绑定或失败，不能作批次完成依据。

媒体网关关闭条件比“队列空”更严格：本批媒体资产已转存、无活动提交，且没有其他批次需要该网关。检查所有非完成队列（包括awaiting_product和failed）的归属及原因；只关闭本任务管理的网关，不杀其他服务。若仍需网关则保留运行并记录原因。

## 断点清单

运行只读助手：

```powershell
. ./scripts/local_environment.ps1
./.venv/Scripts/python.exe .agents/skills/ozon-workbench-operator/scripts/batch_checkpoint.py --run-id <run_id> --runtime-root "../OzonOpsV2" --expected-count <N> --output .local/<run_id>-checkpoint.json
```

脚本从本地upload GET和媒体队列核对seed、供应商、SKU、任务和缺口，不持有Seller密钥、不上传、不代替Seller实时回读。非零exit2表示数量或身份存在异常，读取报告修正后继续。

创建批次时把约定seed清单单独冻结为JSON字符串数组，恢复时增加`--expected-seeds <清单文件>`，以识别“数量相同但商品被换掉”。不能在每次恢复时从当前商品列表重建这份基准。未提供该文件时报告`identity_manifest_checked=false`，只能核对数量和当前记录内部关系。

工作台API读取可从`/api/batches/{run_id}/upload`开始。需要Seller最终核验时使用当前项目`SellerApiAdapter`只读方法，检查返回原始形状，保留响应到E盘，不输出授权配置或密钥。不要为了验收改库存。

## 最终交付格式

先报“约定N款，建品X，媒体Y，审核Z，未完成K”。提供逐款表：seed/名称/1688 Offer+SKU/Ozon offer_id+product_id/task_id/媒体包/当前状态/问题与下一步/证据位置。

只有每个约定seed都满足本次验收才报整批完成。失败或缺资料商品列明原因和需要的最少输入，明确还有哪些独立工作已继续完成。某款被用户明确剔除或替换，记录变更依据，不静默改分母。
