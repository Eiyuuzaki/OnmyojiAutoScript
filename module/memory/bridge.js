/*
 * 在游戏内嵌解释器中执行 Python 的 Frida 脚本。
 *
 * 设计要点：
 *   - 只调用 libclient.so 导出的标准 CPython C API，不写死任何地址；
 *   - PyRun_String 的 start token：257 = Py_file_input（语句），258 = Py_eval_input（表达式）；
 *   - 全程持有 GIL，避免与游戏主线程竞争；
 *   - 返回统一转成 str()，中文等非 ASCII 由调用方用 base64 传递。
 */

var MOD = null, E = null;

function init() {
    if (E) return;
    MOD = Process.getModuleByName("libclient.so");
    E = {};
    MOD.enumerateExports().forEach(function (e) { E[e.name] = e.address; });

    E._ensure  = new NativeFunction(E["PyGILState_Ensure"], "int", []);
    E._release = new NativeFunction(E["PyGILState_Release"], "void", ["int"]);
    E._runStr  = new NativeFunction(E["PyRun_String"], "pointer", ["pointer", "int", "pointer", "pointer"]);
    E._objStr  = new NativeFunction(E["PyObject_Str"], "pointer", ["pointer"]);
    E._asUtf8  = new NativeFunction(E["PyUnicode_AsUTF8"], "pointer", ["pointer"]);
    E._errOcc  = new NativeFunction(E["PyErr_Occurred"], "pointer", []);
    E._errPrt  = new NativeFunction(E["PyErr_Print"], "void", []);
    E._modDict = new NativeFunction(E["PyModule_GetDict"], "pointer", ["pointer"]);
    E._impAdd  = new NativeFunction(E["PyImport_AddModule"], "pointer", ["pointer"]);
    // Py_DecRef 用来释放下面那两个 new reference，否则每次调用都漏一份
    // （长期挂机 + 手动连点采集会在游戏进程里累积到几十 MB）。
    E._decref  = E["Py_DecRef"] ? new NativeFunction(E["Py_DecRef"], "void", ["pointer"]) : null;
}

var PY_FILE = 257, PY_EVAL = 258;

function evalPy(code, mode) {
    init();
    var gil = E._ensure();
    try {
        var main = E._impAdd(Memory.allocUtf8String("__main__"));
        var g = E._modDict(main);
        var r = E._runStr(Memory.allocUtf8String(code), mode, g, g);
        if (r.isNull()) {
            if (!E._errOcc().isNull()) E._errPrt();
            return "__ERR__";
        }
        var s = E._objStr(r);
        if (s.isNull()) {
            if (E._decref) E._decref(r);
            return "__NULL__";
        }
        var u = E._asUtf8(s);
        var out = u.isNull() ? "__NULL__" : u.readUtf8String();
        // 成对释放：PyObject_Str 与 PyRun_String 返回的都是新引用。
        // 注意 u 指向 s 内部缓冲区，必须先读完字符串再 DECREF。
        if (E._decref) {
            E._decref(s);
            E._decref(r);
        }
        return out;
    } finally {
        E._release(gil);
    }
}

rpc.exports = {
    ev: function (code) { return evalPy(code, PY_EVAL); },
    ex: function (code) { return evalPy(code, PY_FILE); },
    ping: function () { return "pong"; }
};
