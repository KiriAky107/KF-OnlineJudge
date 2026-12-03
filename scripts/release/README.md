# Offline Release Tooling

用于基于锁定依赖与离线缓存构建、安装、配置、升级及冷恢复 KF-OnlineJudge 单机发布包。

目标平台基线与交付规范见 [`deploy/release/README.md`](../../deploy/release/README.md)。

## 构建发布包

从干净的已提交代码树执行：

```bash
python3.13 -m scripts.release build \
  --repo /native/checkout \
  --inputs /private/build-inputs.json \
  --output /private/new-bundle \
  --work /private/new-build-work
```

构建过程会校验代码树与锁文件，打包后端生产依赖、前端静态产物、Rust 判题二进制与已签名的运行镜像，并生成完整的 `SHA256SUMS` 校验清单。
