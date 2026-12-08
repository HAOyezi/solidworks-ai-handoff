using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swpublished;

[assembly: AssemblyTitle("SolidWorks Pen Push Pull")]
[assembly: AssemblyVersion("1.2.7.0")]
[assembly: ComVisible(false)]

namespace SwPen
{
    [ComVisible(true)]
    [Guid("BB9FD91E-6FC0-4DCC-9A42-42C9E170053D")]
    [InterfaceType(ComInterfaceType.InterfaceIsIDispatch)]
    public interface IPenAddinCallbacks { }

    [ComVisible(true)]
    [Guid("6D2F9B4E-1A78-4C35-8E60-B7D4C9E2F5A3")]
    [ProgId("SwPen.Addin")]
    [ClassInterface(ClassInterfaceType.None)]
    [ComDefaultInterface(typeof(IPenAddinCallbacks))]
    public sealed class Addin : ISwAddin, IPenAddinCallbacks
    {
        private ISldWorks app;
        private TaskpaneView pane;
        private PenTaskPane control;
        private PenContextController context;

        public bool ConnectToSW(object ThisSW, int Cookie)
        {
            try
            {
                app = (ISldWorks)ThisSW;
                if (!app.SetAddinCallbackInfo2(0L, this, Cookie))
                    throw new InvalidOperationException("无法注册 SolidWorks 加载项回调。");
                string assemblyDirectory = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
                string projectRoot = Path.GetFullPath(Path.Combine(assemblyDirectory, "..", ".."));
                control = new PenTaskPane(projectRoot, Process.GetCurrentProcess().Id);
                pane = app.CreateTaskpaneView2("", "画笔推拉 · 精确距离");
                if (pane == null || !pane.DisplayWindowFromHandlex64(control.Handle.ToInt64()))
                    throw new InvalidOperationException("无法在 SolidWorks 内显示推拉任务窗格。");
                control.AttachToHost();
                control.Visible = true;
                if (!pane.ShowView()) throw new InvalidOperationException("无法展开推拉任务窗格。");
                context = new PenContextController(app, control);
                return true;
            }
            catch (Exception exception)
            {
                string directory = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
                try { File.WriteAllText(Path.Combine(directory, "load-error.txt"), exception.ToString()); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
                string message = "画笔推拉加载失败：" + exception.Message;
                try { if (app != null) app.SendMsgToUser2(message, 2, 0); }
                catch (COMException) { }
                DisconnectFromSW();
                return false;
            }
        }

        public bool DisconnectFromSW()
        {
            if (context != null)
            {
                context.Dispose();
                context = null;
            }
            if (control != null)
            {
                control.Dispose();
                control = null;
            }
            if (pane != null)
            {
                try { pane.DeleteView(); }
                catch (COMException) { }
                Marshal.ReleaseComObject(pane);
                pane = null;
            }
            app = null;
            return true;
        }
    }
}
