import json
import os
from io import BytesIO

from PIL import Image, ImageOps
from pptx import Presentation
from pptx.util import Inches


def generate_ppt(
    plan_file: str,
    slide_images: list[str],
    output_file: str,
) -> str:
    """
    Generate a PowerPoint presentation from slide images.

    Args:
        plan_file: Path to JSON file containing presentation plan
        slide_images: List of paths to slide images in order
        output_file: Path to output PPTX file

    Returns:
        Status message
    """
    # 装入演示文稿计划
    with open(plan_file, "r", encoding="utf-8") as f:
        plan = json.load(f)

    # 根据宽度比确定幻灯片尺寸
    aspect_ratio = plan.get("aspect_ratio", "16:9")
    if aspect_ratio == "16:9":
        slide_width = Inches(13.333)
        slide_height = Inches(7.5)
    elif aspect_ratio == "4:3":
        slide_width = Inches(10)
        slide_height = Inches(7.5)
    else:
        # 默认为 16: 9
        slide_width = Inches(13.333)
        slide_height = Inches(7.5)

    # 创建带有指定维度的演示文稿
    prs = Presentation()
    prs.slide_width = slide_width
    prs.slide_height = slide_height

    # 获得空白布局
    blank_layout = prs.slide_layouts[6]  # 空白布局

    # 添加每个幻灯片映像
    slides_info = plan.get("slides", [])

    for i, image_path in enumerate(slide_images):
        if not os.path.exists(image_path):
            return f"Error: Slide image not found: {image_path}"

        # 添加空白幻灯片
        slide = prs.slides.add_slide(blank_layout)

        # 装入和处理图像
        with Image.open(image_path) as img:
            img = ImageOps.exif_transpose(img)
            image_format = "JPEG"
            if "A" in img.getbands() or "transparency" in img.info:
                img = img.convert("RGBA")
                image_format = "PNG"
            elif img.mode == "P":
                img = img.convert("RGB")

            # 计算在保持宽度比的同时填充幻灯片的尺寸
            img_width, img_height = img.size
            img_aspect = img_width / img_height
            slide_aspect = slide_width / slide_height

            # 转换为 EMU 进行计算
            slide_width_emu = int(slide_width)
            slide_height_emu = int(slide_height)

            if img_aspect > slide_aspect:
                # 图像宽度 - 适合宽度
                new_width_emu = slide_width_emu
                new_height_emu = int(slide_width_emu / img_aspect)
                left = Inches(0)
                top = Inches((slide_height_emu - new_height_emu) / 914400)
            else:
                # 图像更高 - 适合高地
                new_height_emu = slide_height_emu
                new_width_emu = int(slide_height_emu * img_aspect)
                left = Inches((slide_width_emu - new_width_emu) / 914400)
                top = Inches(0)

            # 将已处理的图像保存到字节
            img_bytes = BytesIO()
            img.save(img_bytes, format=image_format, quality=95)
            img_bytes.seek(0)

            # 向幻灯片添加图像
            slide.shapes.add_picture(
                img_bytes,
                left,
                top,
                Inches(new_width_emu / 914400),
                Inches(new_height_emu / 914400),
            )

        # 如果计划有的话，请添加发言者说明
        if i < len(slides_info):
            slide_info = slides_info[i]
            notes = []

            if slide_info.get("title"):
                notes.append(f"Title: {slide_info['title']}")

            if slide_info.get("subtitle"):
                notes.append(f"Subtitle: {slide_info['subtitle']}")

            if slide_info.get("key_points"):
                notes.append("Key Points:")
                for point in slide_info["key_points"]:
                    notes.append(f"  • {point}")

            if notes:
                notes_slide = slide.notes_slide
                text_frame = notes_slide.notes_text_frame
                if text_frame is not None:
                    text_frame.text = "\n".join(notes)

    # 保存演示文稿
    prs.save(output_file)

    return f"Successfully generated presentation with {len(slide_images)} slides to {output_file}"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Generate PowerPoint presentation from slide images"
    )
    parser.add_argument(
        "--plan-file",
        required=True,
        help="Absolute path to JSON presentation plan file",
    )
    parser.add_argument(
        "--slide-images",
        nargs="+",
        required=True,
        help="Absolute paths to slide images in order (space-separated)",
    )
    parser.add_argument(
        "--output-file",
        required=True,
        help="Output path for generated PPTX file",
    )

    args = parser.parse_args()

    try:
        print(
            generate_ppt(
                args.plan_file,
                args.slide_images,
                args.output_file,
            )
        )
    except Exception as e:
        print(f"Error while generating presentation: {e}")
