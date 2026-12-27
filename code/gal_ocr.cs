// In-memory, line-oriented Japanese OCR. Input: int32 LE width, height, Gray8.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Windows.Globalization;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;

class GalJapaneseOcr
{
    static OcrEngine ja, zh;
    // Windows ships split .winmd files; the framework's signatures reference
    // the merged SDK assembly. Resolve those two adapters at runtime.
    static readonly System.Reflection.MethodInfo buffer =
        typeof(WindowsRuntimeBufferExtensions).GetMethod("AsBuffer", new Type[] { typeof(byte[]) });
    static readonly System.Reflection.MethodInfo task =
        typeof(System.WindowsRuntimeSystemExtensions).GetMethods().Single(m =>
            m.Name == "AsTask" && m.IsGenericMethodDefinition &&
            m.GetGenericArguments().Length == 1 && m.GetParameters().Length == 1 &&
            m.GetParameters()[0].ParameterType.GetGenericTypeDefinition() == typeof(Windows.Foundation.IAsyncOperation<>))
            .MakeGenericMethod(typeof(OcrResult));

    static object Recognize(byte[] pixels, int width, int height, bool chinese)
    {
        if (chinese && zh == null)
            zh = OcrEngine.TryCreateFromLanguage(new Language("zh-Hans-CN"));
        if (!chinese && ja == null)
            ja = OcrEngine.TryCreateFromLanguage(new Language("ja-JP"));
        var engine = chinese ? zh : ja;
        if (engine == null)
            return new { error = "language" };
        using (var bitmap = SoftwareBitmap.CreateCopyFromBuffer(
            (Windows.Storage.Streams.IBuffer)buffer.Invoke(null, new object[] { pixels }),
            BitmapPixelFormat.Gray8, width, height))
        {
            var lines = new List<object>();
            var op = engine.RecognizeAsync(bitmap);
            var result = ((Task<OcrResult>)task.Invoke(null, new object[] { op })).GetAwaiter().GetResult();
            foreach (var line in result.Lines)
            {
                int left = width, top = height, right = 0, bottom = 0;
                foreach (var word in line.Words)
                {
                    var r = word.BoundingRect;
                    left = Math.Min(left, (int)r.X);
                    top = Math.Min(top, (int)r.Y);
                    right = Math.Max(right, (int)Math.Ceiling(r.X + r.Width));
                    bottom = Math.Max(bottom, (int)Math.Ceiling(r.Y + r.Height));
                }
                if (right > left && bottom > top && !String.IsNullOrWhiteSpace(line.Text))
                    lines.Add(new { text = line.Text, x = left, y = top,
                                    w = right - left, h = bottom - top });
            }
            return lines;
        }
    }

    [MTAThread]
    static void Main()
    {
        var json = new JavaScriptSerializer();
        using (var input = new BinaryReader(Console.OpenStandardInput()))
        using (var output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)))
        {
            output.AutoFlush = true;
            try
            {
                while (true)
                {
                    int width = input.ReadInt32(), height = input.ReadInt32();
                    bool chinese = width > 8192;
                    if (chinese) width -= 8192;
                    if (width < 1 || height < 1 || width > 4096 || height > 4096)
                        return;
                    var pixels = input.ReadBytes(width * height);
                    if (pixels.Length != width * height)
                        return;
                    try { output.WriteLine(json.Serialize(Recognize(pixels, width, height, chinese))); }
                    catch (Exception e) { output.WriteLine(json.Serialize(new { error = e.HResult })); }
                }
            }
            catch (IOException) { } // parent closed its pipes
        }
    }
}
