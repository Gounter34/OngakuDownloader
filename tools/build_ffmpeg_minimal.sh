#!/bin/sh
# Construye un FFmpeg 9.0.2 mínimo y estático para OngakuDownloader.
#
# Pensado para ejecutarse en un entorno tipo MSYS2/Git Bash con gcc (MinGW-w64),
# make, cmake, ninja, nasm, pkg-config, tar y curl en el PATH. Por ejemplo:
#   - GitHub Actions con msys2/setup-msys2 (UCRT64), o
#   - Windows con WinLibs (gcc/cmake/ninja/nasm) + Git Bash + make/pkg-config.
#
# Uso: sh tools/build_ffmpeg_minimal.sh [directorio_salida]
# Por defecto deja ffmpeg.exe y ffprobe.exe en .tools/ffmpeg-minimal/bin.
#
# Licencia: este build habilita --enable-gpl (libmp3lame). FFmpeg y el binario
# resultante quedan bajo GPLv3. Fuentes y versiones usadas:
#   FFmpeg 9.0.2        https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz
#   zlib 1.3.1          https://github.com/madler/zlib/releases/tag/v1.3.1
#   Opus 1.5.2          https://github.com/xiph/opus/releases/tag/v1.5.2
#   libwebp 1.5.0       https://github.com/webmproject/libwebp/releases/tag/v1.5.0
#   LAME 3.100          https://deb.debian.org/debian/pool/main/l/lame/lame_3.100.orig.tar.gz

set -e

ROOT=$(cd "$(dirname "$0")/.." && pwd)
BUILD="${FFMPEG_BUILD_DIR:-$ROOT/build/ffmpeg-build}"
SRC="$BUILD/src"
EXT="$BUILD/extracted"
PREFIX="$BUILD/prefix"
OUT="${1:-$ROOT/.tools/ffmpeg-minimal/bin}"
JOBS=$(nproc 2>/dev/null || echo 4)

# Los binarios de Windows (cmake, gcc) necesitan rutas C:/... y no /c/...
win_path() {
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -m "$1"
    else
        printf '%s' "$1"
    fi
}
WBUILD=$(win_path "$BUILD")
WPREFIX=$(win_path "$PREFIX")

mkdir -p "$SRC" "$EXT" "$PREFIX/lib/pkgconfig" "$PREFIX/include/lame" "$BUILD/tmp" "$OUT"
export TMPDIR="$WBUILD/tmp"
export TEMP="$WBUILD/tmp"
export TMP="$WBUILD/tmp"
export PKG_CONFIG_PATH="$WPREFIX/lib/pkgconfig"
export PKG_CONFIG_LIBDIR="$WPREFIX/lib/pkgconfig"

fetch() {
    dest="$SRC/$1"; url="$2"
    if [ ! -f "$dest" ]; then
        echo "Descargando $1..."
        curl -fsSL -o "$dest.part" "$url"
        mv "$dest.part" "$dest"
    fi
}

fetch ffmpeg-9.0.2.tar.xz "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz"
fetch zlib-1.3.1.tar.gz "https://github.com/madler/zlib/releases/download/v1.3.1/zlib-1.3.1.tar.gz"
fetch opus-1.5.2.tar.gz "https://github.com/xiph/opus/releases/download/v1.5.2/opus-1.5.2.tar.gz"
fetch libwebp-1.5.0.tar.gz "https://github.com/webmproject/libwebp/archive/refs/tags/v1.5.0.tar.gz"
fetch lame-3.100.tar.gz "https://deb.debian.org/debian/pool/main/l/lame/lame_3.100.orig.tar.gz"

for archive in ffmpeg-9.0.2.tar.xz zlib-1.3.1.tar.gz opus-1.5.2.tar.gz libwebp-1.5.0.tar.gz lame-3.100.tar.gz; do
    if [ ! -d "$EXT/${archive%%.tar.*}" ] && [ ! -d "$EXT/$(echo "$archive" | sed 's/\.orig\.tar\.gz//; s/\.tar\..*//')" ]; then
        tar -xf "$SRC/$archive" -C "$EXT"
    fi
done

build_cmake() {
    name="$1"; shift
    echo "=== $name ==="
    rm -rf "$BUILD/build-$name"
    cmake -S "$WBUILD/extracted/$name" -B "$WBUILD/build-$name" -G Ninja \
        -DCMAKE_C_COMPILER=gcc -DCMAKE_CXX_COMPILER=g++ -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX="$WPREFIX" -DBUILD_SHARED_LIBS=OFF \
        -DCMAKE_PREFIX_PATH="$WPREFIX" "$@"
    cmake --build "$WBUILD/build-$name" -j "$JOBS"
    cmake --install "$WBUILD/build-$name"
}

build_cmake zlib-1.3.1 -DZLIB_BUILD_EXAMPLES=OFF -DZLIB_BUILD_TESTING=OFF
build_cmake opus-1.5.2 -DOPUS_BUILD_TESTING=OFF -DOPUS_BUILD_PROGRAMS=OFF \
    -DOPUS_BUILD_SHARED_LIBRARY=OFF -DOPUS_FIXED_POINT=OFF
build_cmake libwebp-1.5.0 \
    -DWEBP_BUILD_ANIM_UTILS=OFF -DWEBP_BUILD_CWEBP=OFF -DWEBP_BUILD_DWEBP=OFF \
    -DWEBP_BUILD_GIF2WEBP=OFF -DWEBP_BUILD_IMG2WEBP=OFF -DWEBP_BUILD_VWEBP=OFF \
    -DWEBP_BUILD_WEBPINFO=OFF -DWEBP_BUILD_WEBPMUX=OFF -DWEBP_BUILD_EXTRAS=OFF

echo "=== lame-3.100 ==="
(
    cd "$EXT/lame-3.100"
    CC=gcc AR=ar RANLIB=ranlib STRIP=strip ./configure \
        --host=x86_64-w64-mingw32 --prefix="$WPREFIX" --disable-shared --enable-static \
        --disable-frontend --disable-decoder --disable-gtktest --disable-cpml \
        --disable-mp3x --disable-mp3rtp --disable-nasm > "$BUILD/lame-configure.log" 2>&1
    make -j "$JOBS" > "$BUILD/lame-make.log" 2>&1
)
cp "$EXT/lame-3.100/include/lame.h" "$PREFIX/include/lame/lame.h"
cp "$EXT/lame-3.100/libmp3lame/.libs/libmp3lame.a" "$PREFIX/lib/libmp3lame.a"
cp "$PREFIX/lib/libzlibstatic.a" "$PREFIX/lib/libz.a"

cat > "$PREFIX/lib/pkgconfig/zlib.pc" <<EOF
prefix=$WPREFIX
exec_prefix=\${prefix}
libdir=\${prefix}/lib
includedir=\${prefix}/include

Name: zlib
Description: zlib compression library
Version: 1.3.1
Libs: -L\${libdir} -lz
Cflags: -I\${includedir}
EOF
cat > "$PREFIX/lib/pkgconfig/libmp3lame.pc" <<EOF
prefix=$WPREFIX
exec_prefix=\${prefix}
libdir=\${prefix}/lib
includedir=\${prefix}/include

Name: libmp3lame
Description: LAME MP3 encoder
Version: 3.100
Libs: -L\${libdir} -lmp3lame
Cflags: -I\${includedir}
EOF

echo "=== ffmpeg-9.0.2 (mínimo) ==="
cd "$EXT/ffmpeg-9.0.2"
./configure \
    --prefix="$WPREFIX/ffmpeg-out" \
    --arch=x86_64 --target-os=mingw32 \
    --cc=gcc --cxx=g++ --ar=ar --ranlib=ranlib --strip=strip --nm=nm --windres=windres \
    --pkg-config=pkg-config --pkg-config-flags=--static \
    --extra-cflags="-I$WPREFIX/include -O2" \
    --extra-ldflags="-L$WPREFIX/lib" \
    --disable-everything --disable-autodetect --disable-doc --disable-debug \
    --disable-ffplay --disable-avdevice \
    --enable-small --enable-gpl --enable-zlib \
    --enable-libmp3lame --enable-libopus --enable-libwebp \
    --enable-schannel \
    --enable-protocol=file,pipe,http,https,tls,crypto,data \
    --enable-demuxer=matroska,mov,ogg,mp3,aac,flac,mpegts,image2,image2pipe,jpeg_pipe,png_pipe,webp_pipe,data,ffmetadata \
    --enable-muxer=ogg,ipod,mp4,mp3,matroska,webm,image2,adts,null,ffmetadata \
    --enable-decoder=opus,vorbis,aac,aac_latm,mp3,mp3float,flac,mjpeg,png,webp \
    --enable-encoder=libopus,aac,libmp3lame,mjpeg,png \
    --enable-parser=opus,vorbis,aac,aac_latm,mpegaudio,flac,mjpeg,png,webp \
    --enable-filter=scale,crop,format,aformat,aresample,anull,null,setparams,buffer,buffersink,abuffer,abuffersink \
    --enable-bsf=aac_adtstoasc,opus_metadata,extract_extradata,null,mjpeg2jpeg
make -j "$JOBS"

cp ffmpeg.exe ffprobe.exe "$OUT/"
if command -v strip >/dev/null 2>&1; then
    strip --strip-all "$OUT/ffmpeg.exe" "$OUT/ffprobe.exe" || true
fi
ls -l "$OUT/ffmpeg.exe" "$OUT/ffprobe.exe"
echo "FFmpeg mínimo listo en $OUT"
