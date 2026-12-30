param(
    [string]$Title = "选择文件夹",
    [string]$Initial = "",
    [string]$OutputPath = ""
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $code = @'
using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;

public static class ExamFolderPicker
{
    [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
    private class FileOpenDialog { }

    [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr parent);
        void SetFileTypes(uint cFileTypes, IntPtr rgFilterSpec);
        void SetFileTypeIndex(uint iFileType);
        void GetFileTypeIndex(out uint piFileType);
        void Advise(IntPtr pfde, out uint pdwCookie);
        void Unadvise(uint dwCookie);
        void SetOptions(uint fos);
        void GetOptions(out uint pfos);
        void SetDefaultFolder(IShellItem psi);
        void SetFolder(IShellItem psi);
        void GetFolder(out IShellItem ppsi);
        void GetCurrentSelection(out IShellItem ppsi);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string pszName);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string pszTitle);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string pszText);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string pszLabel);
        void GetResult(out IShellItem ppsi);
        void AddPlace(IShellItem psi, int fdap);
        void SetDefaultExtension([MarshalAs(UnmanagedType.LPWStr)] string pszDefaultExtension);
        void Close(int hr);
        void SetClientGuid(ref Guid guid);
        void ClearClientData();
        void SetFilter(IntPtr pFilter);
    }

    [ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        void GetParent(out IShellItem ppsi);
        void GetDisplayName(uint sigdnName, [MarshalAs(UnmanagedType.LPWStr)] out string ppszName);
        void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
        void Compare(IShellItem psi, uint hint, out int piOrder);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    private static extern void SHCreateItemFromParsingName(
        string pszPath, IntPtr pbc, ref Guid riid,
        [MarshalAs(UnmanagedType.Interface)] out IShellItem ppv);

    public static string Pick(string title, string initial, out bool cancelled)
    {
        cancelled = false;
        var dlg = (IFileDialog)new FileOpenDialog();
        uint opts;
        dlg.GetOptions(out opts);
        // FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST
        dlg.SetOptions(opts | 0x00000020u | 0x00000040u | 0x00000800u);
        dlg.SetTitle(title);
        dlg.SetOkButtonLabel("选择此文件夹");
        if (!string.IsNullOrWhiteSpace(initial))
        {
            try
            {
                Guid riid = typeof(IShellItem).GUID;
                IShellItem item;
                SHCreateItemFromParsingName(initial, IntPtr.Zero, ref riid, out item);
                if (item != null) dlg.SetFolder(item);
            }
            catch { }
        }
        var owner = new Form();
        owner.TopMost = true;
        owner.ShowInTaskbar = false;
        owner.StartPosition = FormStartPosition.CenterScreen;
        owner.Size = new System.Drawing.Size(1, 1);
        owner.Show();
        owner.Activate();
        int hr;
        try { hr = dlg.Show(owner.Handle); }
        finally { try { owner.Close(); } catch { } }
        if (hr == unchecked((int)0x800704C7))
        {
            cancelled = true;
            return "";
        }
        if (hr != 0) throw new COMException("文件夹选择窗口打开失败", hr);
        IShellItem result;
        dlg.GetResult(out result);
        string path;
        result.GetDisplayName(0x80058000u, out path); // SIGDN_FILESYSPATH
        return path;
    }
}
'@
    Add-Type -TypeDefinition $code -ReferencedAssemblies System.Windows.Forms, System.Drawing
    $cancelled = $false
    $picked = ""
    $modernError = $null
    try {
        $picked = [ExamFolderPicker]::Pick($Title, $Initial, [ref]$cancelled)
    } catch {
        $modernError = $_
        $cancelled = $false
    }
    if (-not $picked -and -not $cancelled) {
        # 旧式 Windows 文件夹对话框兜底
        $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
        $dlg.Description = $Title
        try { $dlg.ShowNewFolderButton = $true } catch { }
        if ($Initial -and (Test-Path -LiteralPath $Initial)) {
            try { $dlg.SelectedPath = $Initial } catch { }
        }
        $owner = New-Object System.Windows.Forms.Form
        $owner.TopMost = $true
        $owner.ShowInTaskbar = $false
        $owner.StartPosition = 'CenterScreen'
        $owner.Size = New-Object System.Drawing.Size(1, 1)
        $owner.Show()
        $owner.Activate()
        $res = $dlg.ShowDialog($owner)
        $owner.Close()
        if ($res -eq [System.Windows.Forms.DialogResult]::OK) {
            $picked = $dlg.SelectedPath
        } else {
            exit 2
        }
    }
    if ($cancelled) { exit 2 }
    if (-not $picked) {
        if ($modernError) { [Console]::Error.WriteLine("$modernError"); exit 1 }
        exit 2
    }
    if ($OutputPath) {
        [System.IO.File]::WriteAllText($OutputPath, $picked, (New-Object System.Text.UTF8Encoding($false)))
    } else {
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        Write-Output $picked
    }
    exit 0
} catch {
    [Console]::Error.WriteLine("$($_.Exception.Message)")
    exit 1
}