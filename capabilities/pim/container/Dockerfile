# Stage 1: Build — compile protobuf stubs
FROM python:3.12-slim AS builder

WORKDIR /build

COPY requirements.txt requirements-build.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-build.txt

COPY capability.proto .
RUN python -m grpc_tools.protoc \
    --proto_path=. \
    --python_out=. \
    --grpc_python_out=. \
    capability.proto

# Stage 2: Runtime
FROM python:3.12-slim

WORKDIR /app

# TLS verification depends on a current CA bundle.  tesseract reads the
# text of scanned PDF pages and pictures (get_attachment) with its German
# model, which reads English as well; it is run as a program, on a picture
# it is handed.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
        tesseract-ocr tesseract-ocr-deu \
    # The model that guesses how a page is turned: never asked for.
    && rm -f /usr/share/tesseract-ocr/*/tessdata/osd.traineddata \
    && rm -rf /var/lib/apt/lists/*

# Install runtime dependencies only.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy generated gRPC stubs from builder
COPY --from=builder /build/capability_pb2.py .
COPY --from=builder /build/capability_pb2_grpc.py .

# Copy application code
COPY server.py attachments.py caltext.py mailtext.py net.py ./

# Create non-root user
RUN useradd --uid 1000 --create-home pim
USER 1000:1000

EXPOSE 50051

ENTRYPOINT ["python", "server.py"]
