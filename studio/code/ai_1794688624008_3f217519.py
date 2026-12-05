from PIL import Image, ImageDraw
import numpy as np
import math
import random

WIDTH = 480
HEIGHT = 480
FRAMES = 48
DURATION = 50
center_x = WIDTH // 2
center_y = HEIGHT // 2

BACKGROUND_SKY_TOP = (10, 30, 77)
BACKGROUND_SKY_BOTTOM = (43, 90, 156)
BACKGROUND_GROUND_TOP = (58, 110, 143)
BACKGROUND_GROUND_BOTTOM = (26, 62, 94)

def create_background():
    img = Image.new('RGB', (WIDTH, HEIGHT))
    pixels = img.load()
    
    for y in range(HEIGHT):
        if y < 2 * HEIGHT // 3:
            ratio = y / (2 * HEIGHT // 3)
            r = int(BACKGROUND_SKY_TOP[0] + (BACKGROUND_SKY_BOTTOM[0] - BACKGROUND_SKY_TOP[0]) * ratio)
            g = int(BACKGROUND_SKY_TOP[1] + (BACKGROUND_SKY_BOTTOM[1] - BACKGROUND_SKY_TOP[1]) * ratio)
            b = int(BACKGROUND_SKY_TOP[2] + (BACKGROUND_SKY_BOTTOM[2] - BACKGROUND_SKY_TOP[2]) * ratio)
        else:
            ratio = (y - 2 * HEIGHT // 3) / (HEIGHT // 3)
            r = int(BACKGROUND_GROUND_TOP[0] + (BACKGROUND_GROUND_BOTTOM[0] - BACKGROUND_GROUND_TOP[0]) * ratio)
            g = int(BACKGROUND_GROUND_TOP[1] + (BACKGROUND_GROUND_BOTTOM[1] - BACKGROUND_GROUND_TOP[1]) * ratio)
            b = int(BACKGROUND_GROUND_TOP[2] + (BACKGROUND_GROUND_BOTTOM[2] - BACKGROUND_GROUND_TOP[2]) * ratio)
        for x in range(WIDTH):
            pixels[x, y] = (r, g, b)
    return img

def create_noise():
    noise_img = Image.new('RGBA', (WIDTH, HEIGHT))
    for _ in range(500):  # Add subtle texture
        x = random.randint(0, WIDTH-1)
        y = random.randint(0, HEIGHT-1)
        alpha = random.randint(3, 8)
        noise_img.putpixel((x, y), (255, 255, 255, alpha))
    return noise_img

base_bg = create_background()
noise_layer = create_noise().convert('RGBA')
merged_bg = base_bg.copy()
merged_bg.paste(noise_layer, (0, 0), mask=noise_layer)

glyph_points = []
for i in range(16):
    angle = math.radians(i * 360 / 16)
    radius = 20 + 5 * math.sin(angle * 4)  # Organic shape
    glyph_points.append((radius * math.cos(angle), radius * math.sin(angle)))

frames_list = []
particles = []

for i in range(FRAMES):
    img = merged_bg.copy()
    draw = ImageDraw.Draw(img, 'RGBA')
    
    angle = math.radians(i * 360 / FRAMES)
    scale = 1 + (i / FRAMES) * 1.2
    
    transformed_points = []
    for x, y in glyph_points:
        nx = center_x + (x * math.cos(angle) - y * math.sin(angle)) * scale
        ny = center_y + (x * math.sin(angle) + y * math.cos(angle)) * scale
        transformed_points.append((nx, ny))
    
    # Complex glyph with gold fill and blue outline
    draw.polygon(transformed_points, fill=(212, 175, 55), outline=(80, 130, 200), width=2)
    
    # Add subtle glow particles
    for _ in range(6):
        radius = scale * 20 + random.uniform(-5, 5)
        angle_p = random.uniform(0, math.pi*2)
        px = center_x + radius * math.cos(angle_p)
        py = center_y + radius * math.sin(angle_p)
        particles.append((px, py, i))
    
    # Draw and fade particles
    for p in list(particles):
        px, py, start_frame = p
        age = i - start_frame
        if age > 15:
            particles.remove(p)
            continue
            
        size = max(1, int(3 * (1 - age / 15)))
        alpha = int(200 * (1 - age / 15))
        draw.ellipse((px-size, py-size, px+size, py+size), 
                    fill=(240, 220, 90, alpha))

    frames_list.append(img)

frames_list[0].save('out.gif', save_all=True, append_images=frames_list[1:], duration=DURATION, loop=0)