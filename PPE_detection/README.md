## PPE detection assets

This folder contains the standalone PPE demo, project metadata, and class names. Model weight files
(`best.onnx`, `best.pt`, `yolov8n.onnx`, and `yolov8n.pt`) are intentionally not included. Obtain the
weights from an authorized source before running the standalone demo or enabling model-based PPE analytics.

```powershell
python live_ppe.py --ppe-model best.onnx --person-model yolov8n.onnx --source 0
```

In the Visio-IT VMS, PPE analytics uses the shared backend camera and inference pipeline with
`best.onnx` and `best.classes.json`; the standalone demo is not started as another camera reader.
The standalone demo detects PPE in padded person crops when a person model is supplied, which preserves more detail
than running the PPE model on a downscaled full scene. Its default PPE/person confidence thresholds are 0.30/0.25;
adjust them with `--ppe-conf` and `--person-conf` for the camera and lighting, or pass `--conf` to override both.
The model metadata declares AGPL-3.0. Review that license before deployment. The desktop bundle checker also
requires the model weights, so restore them locally before creating a desktop bundle.