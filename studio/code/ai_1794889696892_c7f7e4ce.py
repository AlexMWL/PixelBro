from PIL import Image, ImageDraw, ImageSequence
import numpy as np
import math
import random

def draw_frame(frame_num):
    width, height = 480, 320
    img = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    
    # Gradient background
    for y in range(height):
        color = tuple(int(150 + 100 * (y / height)) for _ in range(3))
        draw.line([(0, y), (width, y)], fill=color + (255,))
    
    # Torch
    torch_radius = 20 + frame_num % 8
    torch_x = width // 2
    torch_y = height - 100
    glow_radius = torch_radius * 2
    for r in range(1, glow_radius):
        color = (255, 165, 0, int(255 * (r / glow_radius)))
        draw.ellipse((torch_x - r, torch_y - r, torch_x + r, torch_y + r), outline=color)
    
    # Fragmented Ebal glyphs
    for i in range(8):
        angle = (frame_num * i) % 360
        x = width // 2 + int(math.cos(math.radians(angle)) * 150)
        y = height // 2 + int(math.sin(math.radians(angle)) * 150)
        size = 30 + frame_num % 8
        for j in range(size):
            draw.ellipse((x - j, y - j, x + j, y + j), outline=(255, 255, 255))
    
    return img

frames = []
for i in range(60):
    frame = draw_frame(i)
    frames.append(frame)

gif = Image.new('RGBA', (480, 320))
gif.save('out.gif', save_all=True, append_images=frames[1:], duration=[int(50 + random.random() * 30) for _ in range(len(frames))], loop=0)