# Ozon 运营工作台

Windows 本地工作台。用同一个批次完成 Ozon 参考采集、1688 真实 SKU 锁定、定价、俄文字段、商品创建、图片与视频生产及媒体回读。正式首页、商品审核、媒体对照、图片处理和上品预检共用透明磨砂界面。

**第一次使用，从[中文操作手册](docs/USER_GUIDE.md)第 1 步开始。** 仓库附了 10 款选品种子示例，安装后就能试导入。正式建品需绑定自己的店铺，实际生图需宿主提供图像生成工具。

**选品种子包**　[Excel / WPS 表格](examples/seed-pack/starter.csv) · [原格式 TXT](examples/seed-pack/starter.txt) · [逐栏填写与导入说明](examples/seed-pack/README.md)

| 想做什么 | 入口 |
| --- | --- |
| 安装、准备自己的种子、绑定店铺 | [手册第 1～3 步](docs/USER_GUIDE.md#setup) |
| 选品、锁 SKU、定价、写字段、建品 | [手册第 4～8 步](docs/USER_GUIDE.md#listing) |
| 生图、单张返修、生成视频与封面 | [手册第 9～12 步](docs/USER_GUIDE.md#media) |
| 授权上传、检查平台回执、处理失败 | [手册第 13～14 步及故障排查](docs/USER_GUIDE.md#publish) |
| 核对媒体实现、运行离线测试 | [媒体文件清单](docs/MEDIA_PIPELINE.md) |

启动后打开 [本机工作台](http://127.0.0.1:8765/)。仓库内含程序、浏览器桥接、四个 Skill、四份原始生图提示词及离线测试。实际种子池、账号、采集记录、商品图片、视频和批次回执由使用者保存在本地。

## 开源许可

本项目采用 [MIT 许可证](LICENSE)。
