import json,re,unicodedata,sys
from pathlib import Path
import local_storage as storage
import ui_text
def language(preview=False):
    if __import__("os").getenv("NASAI_ENGLISH"):return "en"
    try:return json.loads((storage.path('memory/settings.json')).read_text()).get('ui','zh')
    except (OSError,ValueError):return 'zh'
choices={'ui':('zh','en'),'reply':('auto','zh','en'),'summary':('zh','en')}
helptext="""/settings 设置   /settings reply auto|zh|en 回答语言   /settings ui zh|en 界面语言
/settings preset default|precise|translation|creative   /settings strategy auto|strict|sliding
/settings recall on|off 跨会话引用   /settings resume on|off 恢复   /system 提示词（- 清除）
/mode 模型  /think 思考  /context 上下文  /status 状态  /performance 监控  /benchmark 测速
/retry 重新生成  /continue 继续  /cancel 取消  /save 保存  /history 搜索词  /load 会话编号
/memory 关键词  /compress 压缩  /export md|txt|json|zst 导出  /clear 新对话
/stop 停止  /back 返回  /quit 退出  /eject 安全卸载  /help 帮助"""
pairs="""TEXT MODELS (BigMoeOnEdge)|文本模型（BigMoeOnEdge）
IMAGE MODELS (stable-diffusion.cpp)|图像模型（stable-diffusion.cpp）
VIDEO MODELS|视频模型
OTHER MODELS|其他模型
IMAGE UPSCALER|图像放大
mmap (all text/image/upscale/video models)|mmap（全部文本/图像/放大/视频模型）
Import host storage ZIP|导入主机数据 ZIP
Export host storage ZIP|导出主机数据 ZIP
Deploy new model|部署新模型
Delete model|删除模型
UP/DOWN Navigate  ENTER Select|↑↓ 选择  回车 确认
Quick select|快速选择
D Deploy  R Delete  E/S/M/G/K/C/A  P/F/L/I/X/Q|D 部署  R 删除  E 独占 S swap M mmap G 内存上限 K Skills C 编译器常驻 A 桌面控制  P 密码 F 首次部署 L 语言 I 导入 X 导出 Q 退出
PORTABLE - no models deployed yet (D to deploy)|便携版 - 尚未部署模型（按 D 部署）
No models deployed yet - use D to deploy a model|尚未部署模型 - 按 D 部署新模型
Auto swap (RAM-sized swapfile)|自动 swap（按内存算 swapfile）
Auto swap (system managed)|自动 swap（系统管理）
Stop inference|停止推理
ON|开
Memory cap (image models max RAM)|最高内存占用（图像模型）
Skills (prompt skills for text chat)|Skills（文本对话提示词技能）
C  Compiler resident (small model + skills)|C  编译器常驻（小模型 + skills）
A  Desktop control (local agent)|A  桌面控制（本地 agent）
AUTO|自动
First-run setup / dependencies|首次部署 / 依赖安装
Interface Language|界面语言
(max quality, slow)|（极致档，慢）
(balanced)|（均衡档）
(fast)|（快速档）
20 steps|20 步
best quality|质量最强
28 steps|28 步
photoreal main|写实主力
6 steps|6 步
40 steps|40 步
8 steps|8 步
4 steps|4 步
30 steps|30 步
quick draft|快速出图
MENU|菜单
MAC PREVIEW|Mac 预览
Stop inference and safely unmount AI disk|停止推理并安全卸载 AI 分区
Stop, unmount and power off Linux / VM|停止推理、卸载并关闭 Linux 主机或虚拟机
Image upscaler 4x-UltraSharp (single / batch)|图像放大 4x-UltraSharp（单张 / 批量）
Exclusive mode (pause NAS services for AI)|独占模式（暂停 NAS 服务给 AI）
Change launch password|修改启动密码
NOT SET|未设置
Exit menu|退出菜单
Use arrow keys to select an option, then press ENTER.|方向键选择，回车确认
UP/DOWN  Move | ENTER Confirm | 1-5 Select | Q Quit|↑/↓ 选择   回车 确认   1-5 快速选择   Q 退出
UP/DOWN  Navigate     ENTER  Select     1-9  Quick select     Q  Quit|↑/↓ 选择   回车 确认   1-9 快速选择   Q 退出
UP/DOWN Navigate  ENTER Select  1-14 Quick select  E/P/Q|↑/↓ 选择  回车 确认  1-14 快速选择  E 独占  P 密码  Q 退出
Returned from chat preview.|已返回预览菜单
CONFIRMED: preview only; disk and system unchanged.|仅预览，未更改磁盘或系统
Selected:|已选择：
STATUS UNAVAILABLE|状态不可用
DOWNLOADING|下载中
Deployment:|部署状态：
Storage:|存储：
CPU flags:|CPU 指令集：
Inference:|推理引擎：
PENDING - model launch locked|等待校验，模型启动已锁定
VERIFIED|校验通过
PARTIAL - see model states|部分模型未就绪，请看各档状态
OFF|关
NOT INSTALLED|未安装
SIZE MISMATCH|大小不符
READ ERROR|读取失败
READY|就绪
free|可用
total|总计
one model|单模型
active|激活参数
CHAT|对话
Preview mode: simulated replies and switching only.|预览模式，仅模拟回答和模型切换。
SETTINGS    Up/Down   Enter edit   Esc close|设置   ↑↓ 选择   回车修改   Esc 关闭
Auto summary 80% -> 30% | Hardware auto|自动摘要 80% → 30%  硬件自动适配
SELECT MODEL|选择模型
SELECT THINKING EFFORT|选择思考强度
SELECT CONTEXT CAPACITY|选择上下文容量
UP/DOWN  ENTER Switch  ESC Cancel|↑↓ 选择  回车切换  Esc 取消
UP/DOWN  ENTER Select  ESC Cancel|↑↓ 选择  回车确认  Esc 取消
UP/DOWN  ENTER Apply  ESC Cancel|↑↓ 选择  回车应用  Esc 取消
History is preserved. Old model stops first.|先关闭旧模型，保留聊天记录。
Next replies; limited by remaining context.|下次回答生效，受剩余上下文限制。
Reloads the current model; keeps chat history.|重新加载当前模型，保留聊天记录。
Larger context may require more RAM.|更大的上下文可能需要更多内存。
CURRENT|当前
DEFAULT|默认
No separate cap|无独立上限
reasoning tokens|个思考 token
Extra High|极高
Instant|即时
Low|低
Medium|中
High|高
Unlimited|无限
Think:|思考：
Ctx:|上下文：
SYSTEM|系统
YOU|你
REASONING|思考过程
AI [DEMO]|AI [模拟]
PREVIEW|预览
OFFLINE|未加载
GENERATING|生成中
LOADING|加载中
STOPPING|停止中
THINKING|思考强度
SWITCHED|已切换
CONTEXT|上下文
Chat history retained.|已保留聊天记录。
previous model stopped.|旧模型已停止。
Switching|正在切换
Reloading context|重新加载上下文
Starting|正在启动
Stopping|正在停止
safely|安全退出
Model ready|模型就绪
Model load failed|模型加载失败
Start failed|启动失败
Loading / planning hardware...|正在加载并适配硬件…
Already using|正在使用
New chat.|已新建对话。
Settings saved:|设置已保存：
Preview reply saved|已保存模拟回答
No matches|没有匹配记录
Preview: eject disabled|预览模式无法卸载磁盘
Benchmark requires a live model.|测速需要加载真实模型。
Model stopped. /mode to load.|已停止模型，输入 /mode 重新加载。
Retry in new branch. Original retained.|已在新分支重新生成，原回答保留。
Unknown command. Type /help.|未知命令，请输入 /help。
Generation cancelled.|已取消生成。
Cancelled. Saved turns retained.|已取消，已保存的对话仍保留。
Context selection cancelled.|已取消上下文选择。
Thinking selection cancelled.|已取消思考强度选择。
Switch cancelled.|已取消切换。
Next message; no reload.|下条消息生效，无需重载。
Response complete|回答完成
Output limit reached|已达到输出上限
Performance toggle|开关性能监控
Benchmark|性能测试
Monitor|性能监控
Model|模型
Thinking|思考强度
Context|上下文
Preset|预设
Strategy|上下文策略
Recall|跨会话引用
Auto-resume|自动恢复
System|系统提示词
temperature|温度
top_p|累积概率 top_p
top_k|候选数 top_k
repeat_penalty|重复惩罚
seed|随机种子
Ready|就绪
Loaded|已加载
Empty chat|对话为空
No matching chat|找不到会话
Error:|错误：
Turns:|轮数：
Last request:|上次请求：
Prompt|输入
Reasoning|思考
Remaining context|剩余上下文
Summary saved|摘要已保存
originals retained|原文已保留
tokens|token
Generating|正在生成
Summarizing older turns with current model...|正在使用当前模型生成摘要…
Wait for model or /cancel first.|请等待模型就绪，或输入 /cancel。
No previous turn|没有上一轮对话
Demo:|模拟：
saved. Semantic summary requires live model.|已保存，语义摘要需真实模型。
Enlarge terminal (35x12 minimum).|请放大终端，至少 35 列、12 行。
RAM|内存
Read|读取
Temp|温度
Load|负载
used|已用"""
table=dict(line.rsplit('|',1) for line in pairs.splitlines())
pattern=re.compile('|'.join(re.escape(x) for x in sorted(table,key=len,reverse=True)))
def tr(s):
    if s.startswith('/settings  /settings'):return helptext
    if s.startswith('System: '):return '系统提示词：'+s[8:]
    if s.startswith('System  '):return '系统提示词  '+s[8:]
    if s.startswith('/') or re.match(r'^[a-f0-9]{12} ',s) or s.startswith('FTS5'):return s
    return pattern.sub(lambda m:table[m[0]],s)
def width(s):
    return ui_text.text_width(s)
def pad(s,n):
    return ui_text.pad(s,n)
if __name__=='__main__':
    zh=language()=='zh'
    inner=ui_text.menu_inner_width()
    for line in sys.stdin:
        m=re.match(r'^(\x1b\[[0-9;]*m)?(\| )(.*)( \|)(\x1b\[[0-9;]*m)?(\n?)$',line)
        if m:
            ansi=m.group(1) or ''
            inner_text=tr(m.group(3).rstrip()) if zh else m.group(3).rstrip()
            for text in ui_text.box_lines(inner_text,inner):
                print(ansi+'| '+text+' |'+(m.group(5) or ''),end=m.group(6) or '\n')
            continue
        m=re.match(r'^(\x1b\[[0-9;]*m)?\+-+\+(\x1b\[[0-9;]*m)?(\n?)$',line)
        if m:
            print((m.group(1) or '')+'+'+'-'*(inner+2)+'+'+(m.group(2) or ''),end=m.group(3) or '\n')
            continue
        if zh:
            line=tr(line)
        print(line,end='')
