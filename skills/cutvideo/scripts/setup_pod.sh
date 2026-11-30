#!/usr/bin/env bash
# 클라우드 GPU 인스턴스(우분투, NVIDIA 드라이버 설치된 이미지)에 ComfyUI와 MiniMax H3 모델을 준비한다.
# 아직 실제 인스턴스에서 돌려 보지 않았다. 첫 실행 때 한 줄씩 확인하며 진행할 것.
#
#   bash setup_pod.sh            # 기본: /workspace 아래에 설치, 8188 포트로 실행
#   WORKDIR=/data bash setup_pod.sh
#
# 필요한 디스크: 모델 8개가 합쳐 약 68GB(2026-11-12에 파일 크기 확인: 본체 21GB x 2, 텍스트 인코더 15.7GB,
# VAE 3.4GB, LoRA 2GB x 3). ComfyUI와 PyTorch, 비교용 LoRA, 결과물까지 넉넉히 150GB.
# 영구 볼륨(RunPod의 network volume, /workspace)에 두면 인스턴스를 꺼도 다시 받지 않는다.
set -euo pipefail

WORKDIR="${WORKDIR:-/workspace}"
COMFY="$WORKDIR/ComfyUI"
PORT="${PORT:-8188}"
HF="https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main"

nvidia-smi --query-gpu=name,memory.total --format=csv

# 1) ComfyUI
if [ ! -d "$COMFY" ]; then
  python3 -m pip install -U comfy-cli
  comfy --skip-prompt --workspace "$COMFY" install --nvidia
fi

# 2) 모델 (ComfyUI 기본 템플릿 video_minimax_h3_i2v / video_minimax_h3_r2v 가 쓰는 파일)
dl() { # dl <하위폴더> <파일이름> <URL>
  mkdir -p "$COMFY/models/$1"
  if [ ! -s "$COMFY/models/$1/$2" ]; then
    wget -c --progress=dot:giga -O "$COMFY/models/$1/$2.part" "$3"
    mv "$COMFY/models/$1/$2.part" "$COMFY/models/$1/$2"
  fi
}
dl vae              minimax_h3_video_vae_int8_convrot.safetensors      "$HF/vae/minimax_h3_video_vae_int8_convrot.safetensors"
dl vae              minimax_h3_audio_vae_fp32.safetensors              "$HF/vae/minimax_h3_audio_vae_fp32.safetensors"
dl text_encoders    qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors       "$HF/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
dl diffusion_models minimax_h3_fl2va_pruned_int8_convrot.safetensors   "$HF/diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"
dl diffusion_models minimax_h3_ref2va_pruned_int8_convrot.safetensors  "$HF/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"
dl loras            minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors "$HF/loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"
dl loras            minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors  "https://huggingface.co/lightx2v/Minimax-h3-Turbo/resolve/main/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
dl loras            minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors "$HF/loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors"

du -sh "$COMFY/models"/* | sort -h | tail -8

# 3) 실행 (외부에서 접속할 수 있게 0.0.0.0, 인스턴스의 포트 공개 설정도 필요)
comfy --workspace "$COMFY" launch --background -- --listen 0.0.0.0 --port "$PORT"
echo "ComfyUI: http://<인스턴스 주소>:$PORT"
echo "다음: 화면에서 템플릿 'MiniMax H3: Image to Video'를 열어 한 번 실행해 보고, Export (API)로 저장한다."
