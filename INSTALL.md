# 给自动化 agent 的安装说明

本文件面向**执行安装的 AI agent 或脚本**，不是终端用户。人类用户看 [README](README.md)。

所有命令都是非交互的。**不要**调用 `启动.bat`——它包含 `pause` 和浏览器弹窗，会挂住。

---

## 0. 前置检查（缺一不可）

| 项 | 要求 | 检查命令 |
|---|---|---|
| 系统 | Windows 10/11 | `ver` |
| Python | 3.10+ | `python --version` |
| 网络 | 能访问 pypi.org 或镜像 | `pip download --no-deps requests -d %TEMP%\t` |
| 浏览器 | Chrome **或** Edge（Edge 系统自带即可） | 通常无需处理，见第 3 步 |

Python 不在 PATH 时依次尝试 `py -3`、`python3`。

---

## 1. 解压并进入目录

```bat
cd /d <解压后的目录>
```

目录里应当有 `requirements.txt`、`dashboard.py`、`VERSION`。缺任何一个说明包不完整，停止。

---

## 2. 创建虚拟环境并装依赖（约 2 分钟）

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**PyPI 超时**（国内常见）时改用镜像重试：

```bat
.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

**验收标准**（两条都要过）：

```bat
.venv\Scripts\python.exe -m pip check
.venv\Scripts\python.exe -c "import flask, playwright, bs4, ddddocr; print('ok')"
```

---

## 3. 安装浏览器

程序会按 **Chrome → Edge → 内置 Chromium** 顺序自动挑选，通常什么都不用做。

只有三者都没有时才需要装（约 150MB）：

```bat
.venv\Scripts\python.exe -m playwright install chromium
```

---

## 4. 写入配置（二选一）

### 方式 A：账号密码（推荐）

```bat
copy config.example.ini config.ini
```

把 `[common]` 段的 `username`、`password` 改成真实值，其它键不要动。

### 方式 B：Cookie（账号登录会弹验证码时用）

```bat
echo _uid=xxx; fid=xxx; _d=xxx > cookies.txt
```

Cookie 至少包含 `_uid`、`fid`、`_d`，格式 `k=v; k=v`。
同时把 `config.ini` 里的 `use_cookies` 改成 `true`。

> **此时 `/api/health` 的 `configured` 仍然是 `false`，这是正常的。**
> `configured` 表示「凭据 + 课程总数表」都就绪，而课程总数要等第 6 步选课才会生成。
> 判断服务有没有起来，只看 `ok`。

---

## 5. 启动服务

```bash
export FLOWCOURSE_PORT=8766
./.venv/Scripts/python.exe dashboard.py > service.log 2>&1 &
echo $! > launcher.pid
```

**PID 有两个，别用错**：`launcher.pid` 是启动器桩的 PID；真正的服务进程会在启动后
把自己的 PID 写进 `runtime.pid`。**停止时用 `runtime.pid`**（见第 8 步）。

> Windows 上 `.venv\Scripts\python.exe` 是个桩，会再拉起一个真正的解释器。
> `kill` 掉桩的 PID 返回 0，但服务还在跑——这就是"停了却没停"的原因。

浏览器弹窗只有在 `FLOWCOURSE_OPEN_BROWSER=1` 时才触发，不设或设为 0 都不会弹，可以省略。

### 就绪探测（40 秒超时，超时即判失败）

```bash
ok=0
for i in $(seq 1 40); do
  if curl -sf --max-time 2 http://127.0.0.1:8766/api/health -o h.json; then
    if grep -q '"ok":true' h.json; then
      ok=1; echo "ready in ${i}s"; cat h.json; break
    fi
  fi
  sleep 1
done
[ "$ok" = "1" ] || { echo "FAILED: 服务未就绪"; tail -20 service.log; exit 1; }
```

要点：

- `curl -sf` 的 `-f` 必须加。**不加的话 HTTP 500 / 404 也算成功**，探活会误报就绪。
- 只看连通不够，还要校验响应体里 `"ok":true`——旧进程可能占着端口却返回 404。
- `version` 只做记录，**不要**拿它做严格匹配：从运行目录启动时可能读不到 `VERSION`。

期望：

```json
{"ok":true,"version":"1.1.2","configured":false,"courses_ready":false,
 "scanned_at":null,"course_count":0,"run":{"video":false,"quiz":false}}
```

**字段语义（务必区分，否则会误判）**：

| 字段 | 含义 | 什么时候变 true |
|---|---|---|
| `ok` | 服务进程活着 | 一启动就是 true |
| `configured` | 凭据 **且** 课程总数表都就绪 | 第 6 步选课完成后 |
| `courses_ready` | 所有所选课程**都扫描成功** | 首次扫描完成后（约 1–3 分钟） |

> 第 5 步刚结束时 `configured` 和 `courses_ready` 都是 `false`，**这是预期状态，不是错误**。

---

## 6. 选课并启动任务

`configured: false` 说明还没选课。调接口（非交互）：

```bat
curl -s -X POST http://127.0.0.1:8766/api/login -H "Content-Type: application/json" ^
  -d "{\"username\":\"手机号\",\"password\":\"密码\"}"
```

返回课程列表后，把要刷的课传进去：

```bat
curl -s -X POST http://127.0.0.1:8766/api/setup -H "Content-Type: application/json" ^
  -d "{\"courses\":[{\"id\":\"课程ID\",\"name\":\"课程名\"}]}"
```

轮询直到完成（每门课 20–60 秒）：

```bat
curl -s http://127.0.0.1:8766/api/setup/status
```

`finished: true` 之后再启动刷课：

```bat
curl -s -X POST http://127.0.0.1:8766/api/run -H "Content-Type: application/json" ^
  -d "{\"kind\":\"video\",\"on\":true}"
```

---

## 7. 运行期检查（判断顺序不能颠倒）

```bat
curl -s http://127.0.0.1:8766/api/summary
```

1. **先看 `courses_failed`**：非空数组表示有课程扫描失败（例如账号未加入该课、
   页面结构变化）。此时 `courses_ready` 一定是 `false`。
2. **再看 `courses_ready`**：为 `false` 时 `sum_pending` 返回 `null`——
   注意是 `null` 而不是 `0`，`0` 才有"没剩"的含义。
3. **`courses_ready: true` 且 `sum_pending == 0`** 才算全部完成。

| 字段 | 含义 |
|---|---|
| `courses_failed` | 扫描失败的课程名，空数组表示全部成功 |
| `sum_pending` | 剩余任务点；数据不可用时为 `null` |
| `eta` | 预计完成时刻，无剩余时长时为 `null` |
| `run.video` | 刷课进程是否在跑 |
| `playing` | 当前章节与秒数 |

**不要**同时启动两个 `auto_all.py`：同一账号只允许一个播放会话，双开会让两边互相顶下线。

---

## 8. 停止

先停任务：

```bash
curl -s -X POST http://127.0.0.1:8766/api/run \
  -H "Content-Type: application/json" -d '{"kind":"video","on":false}'
```

再按 **runtime.pid** 停服务：

```bash
kill "$(cat runtime.pid)"
```

若 3 秒后仍在响应，用进程树强制结束（连桩一起）：

```bat
taskkill /PID <launcher.pid> /T /F
```

**停止后必须复查**：

```bash
curl -s --max-time 3 -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8766/api/health
```

期望 `000`。若仍是 `200`，说明还有实例占着端口——用 `netstat -ano | findstr :8766`
找到真实 PID 再结束，别以为已经停了。

`FLOWCOURSE_PORT` 只隔离端口，**同一目录里的多个实例仍共用 `config.ini` 和 `totals.json`**，
不要在同一目录里并行起两个。

---

## 9. 常见失败

| 现象 | 原因 | 处理 |
|---|---|---|
| `pip install` 超时 | 网络 | 换清华镜像重试 |
| `import ddddocr` 失败 | 依赖没装全 | `pip install ddddocr` |
| 探活 40 秒仍失败 | 服务没起 / 端口占用 | 看 `service.log`；结束占用 8766 的进程 |
| 探活报 ready 但页面打不开 | 用了 `curl` 没加 `-f` | 必须 `curl -sf` 并校验 `"ok":true` |
| `configured: false` 一直不变 | 还没选课 | 执行第 6 步；已完成选课则是 `totals.json` 没写成 |
| `courses_failed` 非空 | 账号未加入该课 / 扫描失败 | 看 `service.log`，核对课程 ID |
| `courses_ready: false` 超过 3 分钟 | 扫描失败或未登录 | 看 `service.log`；确认凭据有效 |
| CodeBuddy 显示限免状态无法确认 | 缓存缺失、超过 24 小时或活动已到期 | 打开当前账户的 CodeBuddy CLI 检查模型。等待 CLI 刷新目录后重新检测 |
| 已检测到两套 CodeBuddy 产品目录 | 两个默认配置目录都留有缓存 | 将 `CODEBUDDY_CONFIG_DIR` 设置为当前 CLI 使用的目录，再启动控制台 |
| `kill` 后服务仍在 | 杀的是桩 PID | 按 `runtime.pid` 停，或 `taskkill /T` |
| 登录返回 `captcha: true` | 触发验证码 | 改用 Cookie（第 4 步 B） |
| 刷课一启动就退出 | 没有可用浏览器 | 装 Chrome/Edge，或 `playwright install chromium` |
| 章节反复重播 | 平台没判完成 | 正常现象，会一直重试；不要手动清零进度 |

---

## 10. 验收清单

- [ ] `pip check` 无冲突
- [ ] `import flask, playwright, bs4, ddddocr` 成功
- [ ] 探活用 `curl -sf` 且校验 `"ok":true`
- [ ] `/api/health` 返回 `ok: true`，`courses_ready` 初值为 `false`（正常）
- [ ] 完成选课后 `configured: true`
- [ ] 扫描完成后 `courses_ready: true`、`courses_failed: []`、`course_count` 等于所选课程数
- [ ] 点「刷视频」后 `run.video` 变 `true`，`playing.chapter` 有值
- [ ] 按 `runtime.pid` 停止后，`/api/health` 返回 `000`
