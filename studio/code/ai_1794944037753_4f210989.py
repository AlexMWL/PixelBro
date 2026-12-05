from PIL import Image, ImageDraw
import numpy as np
import math
import random

SIZE = 360
FRAMES = 48
DURATION_MS = 60
BG_COLORS = [(10, 15, 30), (20, 25, 50)]
FLOWER_COLORS = [(30, 144, 255), (50, 200, 50), (57, 255, 20)]

def create_gradient(size):
    x, y = np.meshgrid(np.arange(size), np.arange(size))
    center = size // 2
    dist = np.sqrt((x - center)**2 + (y - center)**2)
    norm_dist = dist / (size * 0.7)
    bg_color = np.array(BG_COLORS[0])
    sky_color = np.array(BG_COLORS[1])
    gradient = np.zeros((size, size, 3), dtype=np.uint8)
    for i in range(3):
        gradient[..., i] = ((1 - norm_dist) * bg_color[i] + 
                           norm_dist * sky_color[i]).astype(np.uint8)
    return Image.fromarray(gradient)

def rotate_point(p, angle):
    rad = math.radians(angle)
    x, y = p
    return (x * math.cos(rad) - y * math.sin(rad), 
            x * math.sin(rad) + y * math.cos(rad))

body_points = [
    (-45, 30), (-35, 20), (-25, 0), (-15, -20),
    (0, -60),
    (15, -20), (25, 0), (35, 20), (45, 30)
]

particles = []
stars = [[random.randint(0, SIZE-1), random.randint(0, SIZE-1), 
          random.uniform(-0.1, 0.1), random.uniform(-0.1, 0.1)] for _ in range(50)]

frames = []

for i in range(FRAMES):
    img = create_gradient(SIZE).convert('RGB')
    draw = ImageDraw.Draw(img)
    
    angle = (i * 360) / FRAMES
    rotated_body = [rotate_point(p, angle) for p in body_points]
    center_offset = SIZE // 2
    rotated_body = [(x + center_offset, y + center_offset) for x, y in rotated_body]
    
    draw.polygon(rotated_body, fill=(192, 192, 192))
    
    if i < FRAMES * 0.4:
        for _ in range(2):
            angle = random.uniform(0, math.pi*2)
            speed = 0.5 + (i / FRAMES) * 3
            particles.append([0, 0, i, angle, speed])
    
    new_particles = []
    for p in particles:
        if i - p[2] < 15:
            x = p[0] + math.cos(p[3]) * p[4]
            y = p[1] + math.sin(p[3]) * p[4]
            new_particles.append([x, y, p[2], p[3], p[4]])
            
            age = i - p[2]
            if age < 10:
                size = min(2, age * 0.5)
                color = random.choice([(200, 200, 255), (150, 255, 150)])
            else:
                size = max(3, 8 - (i - p[2]))
                color = random.choice(FLOWER_COLORS)
            
            x_pos = int(x + center_offset)
            y_pos = int(y + center_offset)
            draw.ellipse([x_pos-size, y_pos-size, x_pos+size, y_pos+size], 
                         fill=color, outline=None)
    
    particles = new_particles
    
    for s in stars:
        s[0] += s[2]
        s[1] += s[3]
        if s[0] < 0: s[0] = SIZE-1
        elif s[0] >= SIZE: s[0] = 0
        if s[1] < 0: s[1] = SIZE-1
        elif s[1] >= SIZE: s[1] = 0
        draw.ellipse([s[0]-1, s[1]-1, s[0]+1, s[1]+1], fill=(255, 255, 255))
    
    frames.append(img)

frames[0].save('out.gif', save_all=True, append_images=frames[1:], 
              duration=DURATION_MS, loop=0)