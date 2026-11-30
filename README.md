# MediaGet (MediaGeto)

Flet (Flutter) ve `yt-dlp` tabanlı, masaüstü ve Android uyumlu medya (video ve ses) indirici uygulaması.

## Özellikler

- **Video ve Ses İndirme:** MP4 video (çözünürlük seçimi: video formatına göre `360p` – `2160p 4K`) veya sadece ses (`MP3 192k`, `MP3 320k`, `M4A`) indirme.
- **FFmpeg Desteği:** FFmpeg mevcutsa yüksek kaliteli video+ses birleştirme (`H.264/MP4`) ve MP3 dönüşümü; FFmpeg yoksa tek parça MP4/M4A modu.
- **Canlı İlerleme ve İptal:** İndirme yüzdesi, hız, kalan süre takibi; devam eden analiz veya indirmeyi iptal etme ve yarım kalan `.part` / `.ytdl` dosyalarını temizleme.
- **Akıllı Bağlantı Doğrulama:** Mobil paylaşım metinlerinden URL ayıklama, panodan yapıştırma, temizleme ve geçersiz link uyarıları.
- **Esnek Kayıt Klasörü:** Android ve masaüstü için otomatik yazılabilir klasör seçimi, klasör değiştirme (`FilePicker`) ve yol kopyalama.

## Kurulum ve Masaüstünde Çalıştırma

```bash
pip install -r requirements.txt
python main.py
```

İsteğe bağlı olarak yüksek çözünürlük birleştirme ve MP3 dönüşümü için sistem PATH'ine veya `main.py` yanına `ffmpeg` ekleyebilirsiniz.

## Testleri Çalıştırma

```bash
pip install pytest
pytest -v
```

## Android APK Oluşturma

Proje `.github/workflows/main.yml` üzerinden otomatik olarak Android APK derler veya yerel ortamda Flutter SDK + Android SDK kuruluysa aşağıdaki komutla derlenebilir:

```bash
flet build apk --project "MediaGet" --product "MediaGet" --org "com.mediaget" --description "Mobil Medya Indirici"
```
