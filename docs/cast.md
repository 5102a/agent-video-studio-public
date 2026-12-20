# 版本化三维资产与分镜

[港口灯塔灯光合成示例](../examples/beacon/README.md) 展示了演员、场景、道具和机位的组合。沿用 [v1 剪辑工程](project.md)，另设独立的 cast.json。两个文件的镜头 ID 集合必须一致，帧边界只由剪辑工程定义。

~~~sh
python -B -m avs cast examples/beacon/project.json examples/beacon/cast.json
~~~

Python 入口为 `avs.resolve_cast(manifest_path, project_path)`。仅解析数据，不加载媒体、不启动 Blender、不执行项目提供的脚本。返回按剪辑顺序排列的镜头字典，包含 id、start、end、fps、width、height、camera、action 与该镜头的有效资产。

## 清单约束

- 版本为整数 1，UTF-8 JSON 最大 1 MiB。除 version 外必须提供 assets 与 shots。拒绝重复键与未声明的结构字段。
- assets 按稳定 ID 建表。kind 为 character、set 或 prop。version 为正整数。params 使用一层具名参数，值限字符串、布尔和有限数。模型、绑定或材质的版本由制作者维护。
- 每镜声明 uses、camera 和 action。uses 为无重复资产引用列表，必须包含恰好一处 set。camera 和 action 是已审阅配方的标识。解析器不导入同名模块。具体配方核对受支持的模型、参数和动作。
- 可选 overrides 按资产 ID 覆盖已声明的参数值，不得更改类型、版本和类别。整型和浮点型同属数字。覆盖在副本上完成，不能污染下一镜。
- 源制作缓存签名应使用解析后的镜头描述、实际使用的源码、工具链与配方版本。用完整清单作每个镜头的键会让无关镜头失效。改绑定代码或运行环境时核对依赖并按需升级配方版本。重新剪辑预渲染媒体仍使用 [M3 工作流](production.md)。

## 验收

示例原始镜头均采用 24 fps，每镜 120 帧。先用一镜覆盖验证局部试色，再修改角色全局颜色验证同角色其他镜头变化、试色镜头保持覆盖。改变资产 version 表示显式更新，所有引用该版本的镜头都需要重新评估。可编辑工程检查与成片 review 分开执行。
