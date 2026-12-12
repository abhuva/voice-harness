"""Convert one selected file in the separately installed Docling environment."""

import json
from pathlib import Path
import sys
from time import sleep


PRESET = "granite_docling_v2_500m"
MODEL = "ibm-granite/granite-docling-v2-500m"
REVISION = "5c755096c2bda47ca448794fb842f758dd959a58"
FORMATS = ("md", "json", "html")
FILE_TYPES = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif")


class OCRInterrupted(Exception):
    pass


def convert(source, output, device="cuda"):
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import ConversionStatus, InputFormat
    from docling.datamodel.pipeline_options import VlmConvertOptions, VlmPipelineOptions
    from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption
    from docling.pipeline.vlm_pipeline import VlmPipeline
    from docling_core.types.doc import ImageRefMode

    def report(stage, pages=None):
        temporary = output / "progress.tmp"
        temporary.write_text(json.dumps({"stage": stage, "pages": pages}), encoding="utf-8")
        for attempt in range(3):
            try:
                temporary.replace(output / "progress.json")
                return
            except PermissionError:
                if attempt == 2:
                    raise
                sleep(.05)

    report("loading")
    model = VlmConvertOptions.from_preset(PRESET)
    if model.model_spec.default_repo_id != MODEL:
        raise ValueError("Unexpected Docling model.")
    model.model_spec.revision = REVISION
    options = VlmPipelineOptions(
        vlm_options=model, accelerator_options=AcceleratorOptions(device=AcceleratorDevice(device), num_threads=2),
        generate_picture_images=True, enable_remote_services=False,
    )
    input_format = InputFormat.PDF if source.suffix.lower() == ".pdf" else InputFormat.IMAGE
    converter = DocumentConverter(allowed_formats=[input_format], format_options={
        InputFormat.PDF: PdfFormatOption(pipeline_cls=VlmPipeline, pipeline_options=options),
        InputFormat.IMAGE: ImageFormatOption(pipeline_cls=VlmPipeline, pipeline_options=options),
    })
    converter.initialize_pipeline(input_format)
    report("recognizing")
    result = converter.convert(source)
    if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
        return 1
    report("exporting", len(result.document.pages))
    for extension, save in zip(FORMATS, (result.document.save_as_markdown, result.document.save_as_json,
                                        result.document.save_as_html), strict=True):
        save(output / f"result.{extension}", image_mode=ImageRefMode.EMBEDDED)
    return 2 if result.status == ConversionStatus.PARTIAL_SUCCESS else 0


if __name__ == "__main__":
    sys.exit(convert(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:]))
