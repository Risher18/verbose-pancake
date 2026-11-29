# 先手 · 公网演示版部署包

这是一个**可以直接推送上去就运行**的干净副本：只含运行需要的代码、`web/` 和**示例数据**，
不含你的 `config.local.json`、个人定位、理解缓存与运行期状态。

体积 1.6 MB、零第三方依赖（纯标准库）。

## 它和本机版的区别（先读这一段）

| | 本机版 | 这个部署包 |
|---|---|---|
| 数据 | 你自己的档案 | **示例数据**（产品自带的那套人物：数模/奖学金/辅修） |
| 多人访问 | 只有你 | **每个浏览器一套独立实例**，各玩各的，互不影响 |
| 实例数 | 1 | `XIANZUO_INSTANCES` 控制（默认 4），超出的人会轮流复用 |
| 状态 | 长期保存 | 随容器重启重置；同一浏览器 4 小时内保持自己那套 |
| AI | 本机配置 | 环境变量 `XIANZUO_LLM_*` |

**隔离是怎么做到的**：用的是项目自带的 `多人演示.py` —— 给每个浏览器分配一套
独立的 `data/`，各自起一个完整的 `_demo_worker.py` 进程（8770 起），
前面一个转发口按 cookie 分流。这是「构建期就分好」的做法，不需要改动
`build.py` / `understand.py` 里那些 `BASE / "data"` 的模块级路径。

本地已实测：访客 A 落在 `s2:8771`、访客 B 落在 `s1:8770`，同一访客刷新不变，
两个实例互不可见。

内存估算：每个实例约 60–80 MB，4 个实例 + 转发口约 350–400 MB。
Render 免费档 512 MB，**建议 3–4 个实例**；要接待更多人请升级档位或加实例前先测内存。

如果想重置某人的状态：他自己那套实例重启即复位；容器重启则全部复位。

## 部署（Render 免费档，约 10 分钟）

先决条件：一个 GitHub 账号 + 一个 Render 账号（都用邮箱注册，免费）。

### 1. 把这个目录推成一个**私有**仓库

```powershell
cd C:\Users\34184\Desktop\先手\deploy-xianzuo
git init -b main
git add -A
git commit -m "先手 公网演示版"
git remote add origin https://github.com/<你的账号>/xianzuo-demo.git
git push -u origin main
```

> 一定要选 **private**。虽然已剔掉个人数据，但示例数据里的成绩/排名看着像真人，
> 私有仓库更省事。如果你希望换成完全虚构的数据，告诉我，我改完再推。

### 2. Render 上创建 Web Service

1. 打开 <https://dashboard.render.com> → **New** → **Web Service** → 连接刚建的仓库。
2. 语言选 **Python 3**（会自动读到 `render.yaml` 里的配置）。
3. 关键三项：
   - **Build Command**：`true`（没有依赖要装）
   - **Start Command**：`sh start.sh`
   - **Environment** 里加（`render.yaml` 已带前三个，密钥要手填）：

     | 名称 | 值 |
     |---|---|
     | `XIANZUO_LLM_ENDPOINT` | `https://api.deepseek.com/v1` |
     | `XIANZUO_LLM_MODEL` | `deepseek-flash` |
     | `XIANZUO_LLM_KEY` | 你的 `sk-...`（**Secret**） |

4. 部署完成后拿到地址，形如 `https://xianzuo.onrender.com`。

### 3. 验收

```powershell
node C:\Users\34184\Desktop\先手\deploy-xianzuo\verify-deploy.mjs https://xianzuo.onrender.com
```

（这个脚本随包附带，验首页、手机页、`/api/ping` 的模型状态、以及一次真实的助手调用。）

手机打开 `https://xianzuo.onrender.com/m`。

## 已知限制

- **免费档会休眠**：15 分钟没人访问就睡，下次访问冷启动 30–50 秒（它会先拉起 4 个实例再响应）。测之前先自己打开热一下。
- **实例数固定**：`XIANZUO_INSTANCES=4` 意味着最多 4 个浏览器各占一套；第 5 个开始会轮流复用别人的实例（会看到别人的点击痕迹）。要接待更多人，升级档位再把实例数调大。
- **没有先手 ↔ 拾光的互通**：那依赖两台应用跑在同一台机器、共用本机目录，公网部署没有这个条件（拾光那边已经是同源 Pages 版）。
- 渲染页 727 KB / 次，免费档带宽够小范围测试。

## 换成 Docker / 其他平台

任何能跑 Python 3.10+ 的平台都行，只要：

```
启动命令：sh start.sh
环境变量：XIANZUO_HOST / PORT（平台注入）/ XIANZUO_LLM_ENDPOINT / XIANZUO_LLM_MODEL / XIANZUO_LLM_KEY
```

`server.py` 只依赖标准库，不需要 `pip install`。
