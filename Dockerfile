# MiniVectorDB container image.
#
#   docker build -t minivectordb:latest .
#   docker run --rm -i -v minivectordb-data:/data minivectordb:latest
#
# The database exchanges JSON Lines over stdin/stdout and logs to stderr.
# Data lives in /data. The binary only depends on glibc at run time.

FROM ubuntu:24.04 AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends g++ \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY src ./src
COPY train.cpp /src/train.cpp
RUN g++ -std=c++17 -O2 -o /src/make-training /src/train.cpp \
 && mkdir /profile \
 && g++ -std=c++17 -O3 -flto -fno-math-errno -ffp-contract=off -Wall -Wextra \
        -fprofile-generate=/profile -static-libstdc++ -static-libgcc \
        -o /src/minivectordb src/main.cpp src/common.cpp src/sql.cpp src/storage.cpp src/db.cpp \
 && /src/make-training > /tmp/training.jsonl \
 && /src/minivectordb --data-dir /tmp/training-data < /tmp/training.jsonl > /dev/null \
 && g++ -std=c++17 -O3 -flto -fno-math-errno -ffp-contract=off -Wall -Wextra \
        -fprofile-use=/profile -fprofile-correction -Werror=missing-profile \
        -static-libstdc++ -static-libgcc \
        -o /src/minivectordb src/main.cpp src/common.cpp src/sql.cpp src/storage.cpp src/db.cpp \
 && strip /src/minivectordb

FROM ubuntu:24.04
COPY --from=build /src/minivectordb /app/minivectordb
RUN mkdir -p /data
VOLUME ["/data"]
WORKDIR /app
ENTRYPOINT ["/app/minivectordb"]
CMD ["--data-dir", "/data"]
