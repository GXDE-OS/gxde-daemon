#!/usr/bin/python3
import os
import pydbus 
import subprocess
import gi.repository

loop = gi.repository.GLib.MainLoop()

homePath = os.getenv("HOME")
configPath = f"{homePath}/.config/GXDE/gxde-requ/gxde-requ-setting.qaq"

# gxde-requ 用 QSettings::IniFormat 读写这个文件：值里的反斜杠和双引号会被
# 转义，带特殊字符的值外面还会再包一层双引号。这里直接读原始行会把转义符
# 一起留下，例如「快速黑屏」的命令会读成 sh -c \"sleep 0.5 && ...\"，
# 与热区设置窗口按钮上的命令对不上，表现为设置完再打开窗口时不会高亮已选项
# （看起来像没保存成功）。按 Qt 的规则解码后再返回。
_QT_INI_ESCAPES = {
    "\\": "\\",
    '"': '"',
    "n": "\n",
    "t": "\t",
    "r": "\r",
}

def DecodeQtIniValue(value):
    value = value.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    result = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            result.append(_QT_INI_ESCAPES.get(nxt, nxt))
            i += 2
        else:
            result.append(ch)
            i += 1
    return "".join(result)

def ReadCornerEdge(place):
    if (not os.path.exists(configPath)):
        return "a"
    prefix = f"{place}Shell="
    edgeAction = ""
    with open(configPath, "r") as file:
        for i in file.read().splitlines():
            if (i.startswith(prefix)):
                edgeAction = DecodeQtIniValue(i[len(prefix):])
    return edgeAction

def SetCornerEdge(place, action):
    # 支持 TopLeft、TopRight、LowerLeft 和 LowerRight
    if (action == ""):
        # 如果为空则使用 --clear 参数
        subprocess.run(["gxde-requ-setter", "--clear", place], check=False)
        return
    # 阻塞到 setter 写完配置再返回，保证紧接着的 Read 调用能读到新值。
    subprocess.run(["gxde-requ-setter", "--set", place, action], check=False)

class ScreenEdge(object):
    """    
        <node>
            <interface name='com.gxde.daemon.corneredge'>
                <method name='SetBottomLeft'>
                    <arg type='s' name='action' direction='in'/>
                </method>
                <method name='SetBottomRight'>
                    <arg type='s' name='action' direction='in'/>
                </method>
                <method name='SetTopLeft'>
                    <arg type='s' name='action' direction='in'/>
                </method>
                <method name='SetTopRight'>
                    <arg type='s' name='action' direction='in'/>
                </method>

                <method name='BottomLeftAction'>
                    <arg type='s' name='action' direction='out'/>
                </method>
                <method name='BottomRightAction'>
                    <arg type='s' name='action' direction='out'/>
                </method>
                <method name='TopLeftAction'>
                    <arg type='s' name='action' direction='out'/>
                </method>
                <method name='TopRightAction'>
                    <arg type='s' name='action' direction='out'/>
                </method>
            </interface>
        </node>
    """
    
    def SetBottomLeft(self, s):
        os.system("killall gxde-requ -9")
        return SetCornerEdge("LowerLeft", s)
    
    def SetBottomRight(self, s):
        os.system("killall gxde-requ -9")
        return SetCornerEdge("LowerRight", s)

    def SetTopLeft(self, s):
        os.system("killall gxde-requ -9")
        return SetCornerEdge("TopLeft", s)

    def SetTopRight(self, s):
        os.system("killall gxde-requ -9")
        return SetCornerEdge("TopRight", s)
    
    def TopLeftAction(self):
        return ReadCornerEdge("TopLeft")

    def TopRightAction(self):
        return ReadCornerEdge("TopRight")
    
    def BottomLeftAction(self):
        return ReadCornerEdge("LowerLeft")

    def BottomRightAction(self):
        return ReadCornerEdge("LowerRight")
    

bus = pydbus.SessionBus()
bus.publish("com.gxde.daemon.corneredge", ScreenEdge())
loop.run()